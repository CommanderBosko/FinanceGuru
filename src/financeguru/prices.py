import math
import re
import sys
import traceback
from decimal import Decimal
from typing import Callable, NamedTuple, TypeVar

from PySide6.QtCore import QThread, Signal

from financeguru.currencies import PIVOT_BASE
from financeguru.money import to_decimal
from financeguru.repositories import currency_rates as rates_repo

_T = TypeVar("_T")

# Shown to the user on any fetch failure. The raw exception (which can include
# URLs, hostnames, and proxy details) is logged to stderr instead of the UI.
_FETCH_ERROR_MSG = "Could not fetch market data. Check your connection and try again."

# Per-request socket timeout (connect + read), in seconds. yfinance passes its
# own 30s default to every request and re-fetches cookies/crumbs, so one
# high-level call can issue several requests. Capping the timeout here bounds how
# long any single blocking network call can run, so a stalled Yahoo endpoint
# unwinds promptly — including when the window is closed mid-fetch — instead of
# pinning the worker thread until the process exits.
_REQUEST_TIMEOUT_S = 8.0

# How long to wait for a cancelled fetcher to unwind before giving up: one
# in-flight request, bounded by the socket cap above, plus a little headroom.
_STOP_WAIT_MS = int(_REQUEST_TIMEOUT_S * 1000) + 1000


# Appended wherever failed tickers are named to the user. A mistyped symbol and a
# rate-limited request look identical from here (both just raise), so name both
# causes rather than sending the user off to check a connection that is fine.
FETCH_FAILED_HINT = (
    "This can be a temporary network or rate-limit issue, or Yahoo Finance may not "
    "know the symbol. Check the spelling (foreign listings need a suffix, such as "
    "VOD.L), or try again shortly."
)

_CLASS_SHARE_RE = re.compile(r"([A-Z0-9]+)\.([ABC])")


def _yahoo_symbol(ticker: str) -> str:
    """The symbol to request from Yahoo for a ticker as the user typed it.

    Yahoo writes US share classes with a hyphen (BRK-B) and reserves the dot for
    exchange suffixes (VOD.L), so "BRK.B" returns nothing. .A/.B/.C are not
    exchange suffixes, which makes this rewrite unambiguous.
    """
    match = _CLASS_SHARE_RE.fullmatch(ticker)
    return f"{match[1]}-{match[2]}" if match else ticker


# ── Quote currencies ────────────────────────────────────────────────────────
# The whole app is dollar-denominated, but Yahoo quotes each listing in its
# exchange's own unit — so 127.05 for VOD.L is 127 *pence*, not $127.

# Quote units that are a hundredth of a published currency. Case matters: Yahoo
# uses "GBp" for pence and "GBP" for pounds.
_MINOR_UNITS = {"GBp": "GBP", "GBX": "GBP", "ZAc": "ZAR", "ZAC": "ZAR", "ILA": "ILS"}


class Quote(NamedTuple):
    price: float
    currency: str | None  # as Yahoo reports it; None if it didn't say


def load_rates() -> dict[str, Decimal]:
    """The cached exchange rates (the Currency Converter keeps them current).

    Reads the database, so call it on the GUI thread, never from a fetcher.
    """
    cached = rates_repo.get_cached(PIVOT_BASE)
    return cached.rates if cached is not None else {}


def to_usd(amount, currency: str | None, rates: dict[str, Decimal]) -> Decimal | None:
    """``amount`` in dollars, or None when there is no usable rate for it.

    None must be treated as "no price": showing the foreign figure behind a
    dollar sign is the bug this exists to prevent.
    """
    value = to_decimal(amount)
    if currency == "USD":
        return value
    if currency in _MINOR_UNITS:
        value, currency = value / 100, _MINOR_UNITS[currency]
    usd, rate = rates.get("USD"), rates.get(currency or "")
    if any(r is None or not r.is_finite() or r <= 0 for r in (usd, rate)):
        return None
    # Six places, not cents: a share quoted in rupiah is worth fractions of one.
    return (value * usd / rate).quantize(Decimal("0.000001"))


def no_rate_reason(currency: str | None) -> str:
    """Why a quote couldn't be converted, phrased for the user."""
    if not currency:
        return "Yahoo Finance did not say which currency it is quoted in"
    return f"no exchange rate from {_MINOR_UNITS.get(currency, currency)} to US dollars"


def _safe_count(value) -> int:
    """Coerce an analyst-recommendation cell to a non-negative int.

    These come from a pandas row and can be NaN when a ticker has no coverage;
    ``int(float('nan'))`` raises, so guard finiteness explicitly and treat any
    missing/NaN/negative value as zero rather than failing the whole fetch.
    """
    try:
        n = float(value)
    except (TypeError, ValueError):
        return 0
    return int(n) if math.isfinite(n) and n >= 0 else 0


def _make_session():
    """A curl_cffi session preserving yfinance's Chrome impersonation while
    forcing a short per-request socket timeout.

    yfinance defaults to a curl_cffi ``Session(impersonate="chrome")`` (the
    impersonation is what keeps Yahoo from blocking the requests) and passes
    ``timeout=30`` explicitly on every request, which overrides any session-level
    default. We subclass the session to *cap* that timeout instead, so the native
    socket timeout — not a wrapper thread — bounds every call. This is what lets
    us drop the old daemon-thread timeout and the leak that came with it.
    """
    from curl_cffi import requests as _creq

    class _CappedSession(_creq.Session):
        def request(self, *args, **kwargs):
            t = kwargs.get("timeout")
            kwargs["timeout"] = (
                _REQUEST_TIMEOUT_S if t is None else min(t, _REQUEST_TIMEOUT_S)
            )
            return super().request(*args, **kwargs)

    return _CappedSession(impersonate="chrome")


def _safe_call(fn: Callable[[], _T]) -> tuple[bool, _T | None]:
    """Run fn() directly, returning ``(ok, value)``.

    ``ok`` is True only when fn() ran to completion; it is False if it raised.
    This lets the caller tell a genuine "no data" result (ok=True, value=None)
    apart from a fetch that failed (ok=False), so per-ticker network or
    rate-limit failures can be surfaced instead of silently blanking a value.

    yfinance now applies its own socket timeout (capped via :func:`_make_session`),
    so a stalled fetch raises rather than hanging — no wrapper thread is needed to
    bound it, and a timeout surfaces here as ``ok=False``.
    """
    try:
        return True, fn()
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return False, None


class _TickerFetcher(QThread):
    """A QThread that fetches per-ticker data and can be cancelled on teardown.

    ``cancel()`` sets a flag the run loop checks between tickers, so quitting the
    app or closing a dialog mid-fetch unwinds promptly — the worst-case wait is
    one in-flight request, bounded by the socket cap — instead of the thread
    being destroyed while still running (which aborts the process).
    """

    def __init__(self, tickers: list[str], parent=None):
        super().__init__(parent)
        self._tickers = tickers
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True


class PriceFetcher(_TickerFetcher):
    prices_ready = Signal(dict)   # {ticker: Quote | None} — None if it failed or has no price
    fetch_error = Signal(str)
    partial_error = Signal(list)  # [ticker, ...] that timed out or errored

    def run(self) -> None:
        try:
            import yfinance as yf
            session = _make_session()
            prices: dict[str, Quote | None] = {}
            failed: list[str] = []
            for ticker in self._tickers:
                if self._cancelled:
                    return
                ok, value = _safe_call(
                    lambda t=ticker: self._fetch_price(yf, t, session)
                )
                prices[ticker] = value if ok else None
                if not ok:
                    failed.append(ticker)
            if self._cancelled:
                return
            self.prices_ready.emit(prices)
            if failed:
                self.partial_error.emit(failed)
        except Exception:
            if self._cancelled:
                return
            traceback.print_exc(file=sys.stderr)
            self.fetch_error.emit(_FETCH_ERROR_MSG)

    @staticmethod
    def _fetch_price(yf, ticker: str, session) -> Quote | None:
        # Coerce and sanity-check the network value: yfinance can return None,
        # NaN, or absurd numbers for delisted/bad tickers, which would otherwise
        # propagate silently into market-value and gain/loss as "nan".
        symbol = _yahoo_symbol(ticker)
        yf_ticker = yf.Ticker(symbol, session=session)
        lp = float(yf_ticker.fast_info.last_price)
        if not math.isfinite(lp) or lp <= 0:
            return None
        # No extra request: last_price has already loaded the metadata this reads.
        return Quote(lp, _quote_currency(yf_ticker, symbol))


def _quote_currency(yf_ticker, symbol: str) -> str | None:
    """The unit ``symbol`` is quoted in, or None if Yahoo doesn't say.

    Only a symbol with an exchange suffix is left unknown; an unsuffixed one is a
    US listing, and losing its price over missing metadata would be worse.
    """
    _, currency = _safe_call(lambda: yf_ticker.fast_info.currency)
    return currency or (None if "." in symbol else "USD")


# {ticker: {"action": str|None, "target": float|None, "count": int|None,
#           "currency": str|None}} — currency is the unit target is quoted in.
# Tickers whose fetch failed are absent, so a failure is never mistaken for "no
# analyst coverage" and written over data that is already stored.
TipData = dict[str, dict]


def _consensus(strong_buy: int, buy: int, hold: int, sell: int, strong_sell: int) -> str | None:
    """The label nearest the average rating, or None with no ratings.

    Cut-offs sit halfway between neighbouring ratings on both sides of Hold, so
    a unanimous panel always gets its own label and Sell mirrors Buy.
    """
    count = strong_buy + buy + hold + sell + strong_sell
    if not count:
        return None
    average = (strong_buy * 2 + buy - sell - strong_sell * 2) / count
    if average >= 1.5:
        return "Strong Buy"
    if average >= 0.5:
        return "Buy"
    if average > -0.5:
        return "Hold"
    if average > -1.5:
        return "Sell"
    return "Strong Sell"


class TipFetcher(_TickerFetcher):
    tips_ready = Signal(dict)
    fetch_error = Signal(str)
    partial_error = Signal(list)  # [ticker, ...] that timed out or errored

    def run(self) -> None:
        try:
            import yfinance as yf
            session = _make_session()
            result: TipData = {}
            failed: list[str] = []
            for ticker in self._tickers:
                if self._cancelled:
                    return
                symbol = _yahoo_symbol(ticker)
                yf_ticker = yf.Ticker(symbol, session=session)
                ok, value = _safe_call(lambda t=yf_ticker: self._fetch_one(t))
                fetch_failed, data = value if ok and value is not None else (True, None)
                if fetch_failed or data is None:
                    failed.append(ticker)
                    continue
                # Unlike prices this costs a request of its own, so only pay for
                # it when the symbol names a non-US exchange.
                data["currency"] = "USD"
                if data["target"] is not None and "." in symbol:
                    data["currency"] = _quote_currency(yf_ticker, symbol)
                result[ticker] = data
            if self._cancelled:
                return
            self.tips_ready.emit(result)
            if failed:
                self.partial_error.emit(failed)
        except Exception:
            if self._cancelled:
                return
            traceback.print_exc(file=sys.stderr)
            self.fetch_error.emit(_FETCH_ERROR_MSG)

    @staticmethod
    def _fetch_one(t) -> tuple[bool, dict]:
        """Return ``(failed, data)``.

        ``failed`` is True when a network fetch errored (e.g. a capped-timeout or
        rate-limit), as opposed to a ticker that simply has no analyst coverage
        (no error, just empty data). Each field is fetched independently so one
        missing field doesn't blank the other; an error in either marks the
        ticker failed so the view can name it to the user.
        """
        action = None
        target = None
        count = None
        failed = False
        try:
            pts = t.analyst_price_targets
            if pts and pts.get("mean"):
                mean = float(pts["mean"])
                # Reject NaN/inf/non-positive so they don't reach the UI as "nan".
                target = mean if math.isfinite(mean) and mean > 0 else None
        except Exception:
            traceback.print_exc(file=sys.stderr)
            failed = True
        try:
            summary = t.recommendations_summary
            if summary is not None and not summary.empty:
                # prefer current-month row, else most recent
                row = summary[summary["period"] == "0m"]
                if row.empty:
                    row = summary.iloc[[0]]
                row = row.iloc[0]
                strong_buy = _safe_count(row.get("strongBuy", 0))
                buy = _safe_count(row.get("buy", 0))
                hold = _safe_count(row.get("hold", 0))
                sell = _safe_count(row.get("sell", 0))
                strong_sell = _safe_count(row.get("strongSell", 0))
                count = strong_buy + buy + hold + sell + strong_sell
                action = _consensus(strong_buy, buy, hold, sell, strong_sell)
        except Exception:
            traceback.print_exc(file=sys.stderr)
            failed = True
        return failed, {"action": action, "target": target, "count": count}


def cancel_fetcher(fetcher: _TickerFetcher | None) -> None:
    """Ask a fetcher to stop, without waiting. Safe with ``None``.

    Not enough on its own before teardown — follow it with :func:`stop_fetcher`.
    It exists so a window with several fetchers can cancel them all first and
    wait for them together, instead of one full wait after another.
    """
    if fetcher is not None:
        fetcher.cancel()


def stop_fetcher(fetcher: _TickerFetcher | None) -> None:
    """Cancel an in-flight fetcher and block until its run loop unwinds.

    Safe to call with ``None`` or an already-finished fetcher. Call from
    window/dialog teardown so a QThread is never destroyed while still running.

    cancel() only takes effect between tickers, and a single ticker can issue
    several socket-capped requests (TipFetcher fetches two fields), so the
    bounded wait can be outrun. If it is, fall back to an unbounded wait — the
    per-request socket cap and finite ticker list keep that from hanging — so
    the no-crash guarantee holds even in the worst case.
    """
    cancel_fetcher(fetcher)
    if fetcher is not None and fetcher.isRunning():
        if not fetcher.wait(_STOP_WAIT_MS):
            fetcher.wait()
