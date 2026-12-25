"""Tests for the fetch plumbing in prices.py.

The fetchers themselves are QThreads that hit the network, but the per-ticker
success/failure decision lives in `_safe_call`, which is pure and fast to test.
This is what lets the views tell a genuine empty result apart from a fetch that
errored. `_make_session` is also covered: it must cap the per-request socket
timeout, which is what bounds a blocking call (replacing the old daemon-thread
timeout) so a stalled fetch can't pin the worker thread.
"""
import time
import types
from decimal import Decimal

import pytest

from financeguru import prices
from financeguru.prices import (
    PriceFetcher,
    Quote,
    TipFetcher,
    _REQUEST_TIMEOUT_S,
    _consensus,
    _safe_call,
    _yahoo_symbol,
    cancel_fetcher,
    stop_fetcher,
    to_usd,
)


def test_returns_ok_with_value_on_success():
    ok, value = _safe_call(lambda: 42)
    assert ok is True
    assert value == 42


def test_success_with_none_value_is_still_ok():
    # A function that legitimately returns None (e.g. a delisted ticker) is a
    # success, not a failure — ok must be True so the view doesn't warn.
    ok, value = _safe_call(lambda: None)
    assert ok is True
    assert value is None


def test_exception_is_reported_as_failure():
    def boom():
        raise RuntimeError("network down")

    ok, value = _safe_call(boom)
    assert ok is False
    assert value is None


# ---- Quote currencies, symbols and consensus labels (pure) ----

# 1 USD in each currency, the shape repositories.currency_rates returns.
_RATES = {
    "USD": Decimal("1"), "GBP": Decimal("0.8"), "JPY": Decimal("150"),
    "ZAR": Decimal("20"), "ILS": Decimal("4"),
}


@pytest.mark.parametrize("amount, currency, expected", [
    (110.5, "USD", "110.5"),
    (3540.0, "JPY", "23.6"),
    (127.05, "GBP", "158.8125"),
    (127.05, "GBp", "1.588125"),   # pence — the case is the only difference
    (127.05, "GBX", "1.588125"),
    (2000, "ZAc", "1"),
    (400, "ILA", "1"),
])
def test_to_usd_converts_from_the_quoted_unit(amount, currency, expected):
    assert to_usd(amount, currency, _RATES) == Decimal(expected)


def test_to_usd_needs_no_rates_for_dollars():
    assert to_usd(110.5, "USD", {}) == Decimal("110.5")


@pytest.mark.parametrize("currency, rates", [
    ("KWD", _RATES),
    (None, _RATES),
    ("GBP", {}),
    ("GBP", {"USD": Decimal("1"), "GBP": Decimal("0")}),
    ("GBP", {"USD": Decimal("1"), "GBP": Decimal("NaN")}),
])
def test_to_usd_is_none_without_a_usable_rate(currency, rates):
    assert to_usd(10, currency, rates) is None


@pytest.mark.parametrize("ticker, symbol", [
    ("BRK.B", "BRK-B"), ("BF.A", "BF-A"), ("BRK-B", "BRK-B"),
    ("AAPL", "AAPL"), ("VOD.L", "VOD.L"), ("7203.T", "7203.T"), ("BHP.AX", "BHP.AX"),
])
def test_only_us_class_shares_are_rewritten_for_yahoo(ticker, symbol):
    assert _yahoo_symbol(ticker) == symbol


@pytest.mark.parametrize("ratings, label", [
    ((10, 0, 0, 0, 0), "Strong Buy"),
    ((0, 10, 0, 0, 0), "Buy"),
    ((0, 0, 10, 0, 0), "Hold"),
    ((0, 0, 0, 10, 0), "Sell"),
    ((0, 0, 0, 0, 10), "Strong Sell"),
    ((1, 1, 1, 0, 0), "Buy"),
    ((0, 0, 0, 0, 0), None),
])
def test_consensus_label(ratings, label):
    assert _consensus(*ratings) == label


def test_consensus_treats_sell_as_the_mirror_of_buy():
    opposite = {"Strong Buy": "Strong Sell", "Buy": "Sell", "Hold": "Hold",
                "Sell": "Buy", "Strong Sell": "Strong Buy"}
    for strong_buy in range(5):
        for buy in range(5):
            for hold in range(5):
                label = _consensus(strong_buy, buy, hold, 0, 0)
                if label is not None:
                    assert _consensus(0, 0, hold, buy, strong_buy) == opposite[label]


def _fake_yf(requested, *, price=100.0, **info):
    """A yfinance stand-in recording which symbols are asked for."""
    def ticker(symbol, session=None):
        requested.append(symbol)
        return types.SimpleNamespace(
            ticker=symbol, fast_info=types.SimpleNamespace(last_price=price, **info))
    return types.SimpleNamespace(Ticker=ticker)


def test_fetch_price_asks_yahoo_for_the_hyphenated_class_share():
    requested: list = []
    quote = PriceFetcher._fetch_price(_fake_yf(requested, currency="USD"), "BRK.B", None)
    assert requested == ["BRK-B"]
    assert quote == Quote(100.0, "USD")


def test_fetch_price_reports_the_quote_currency():
    quote = PriceFetcher._fetch_price(_fake_yf([], price=127.05, currency="GBp"), "VOD.L", None)
    assert quote == Quote(127.05, "GBp")


def test_missing_currency_is_only_assumed_to_be_dollars_for_us_symbols():
    # No `currency` attribute at all, so the lookup itself raises.
    assert PriceFetcher._fetch_price(_fake_yf([]), "AAPL", None).currency == "USD"
    assert PriceFetcher._fetch_price(_fake_yf([]), "BRK.B", None).currency == "USD"
    assert PriceFetcher._fetch_price(_fake_yf([]), "VOD.L", None).currency is None


# _make_session pulls in curl_cffi, which only exists inside `nix develop`.
pytest.importorskip("curl_cffi")


def _capture_request_timeout(monkeypatch, **request_kwargs):
    """Build a session and record the timeout it forwards to the base session."""
    from curl_cffi import requests as creq

    from financeguru.prices import _make_session

    captured = {}

    def fake_request(self, *args, timeout=None, **kwargs):
        captured["timeout"] = timeout
        return "ok"

    monkeypatch.setattr(creq.Session, "request", fake_request)
    session = _make_session()
    session.request("GET", "https://example.com", **request_kwargs)
    return captured["timeout"]


def test_session_caps_an_explicit_timeout(monkeypatch):
    # yfinance passes timeout=30 explicitly; the session must clamp it down so
    # the native socket timeout bounds every request.
    assert _capture_request_timeout(monkeypatch, timeout=30) == _REQUEST_TIMEOUT_S


def test_session_applies_cap_when_no_timeout_given(monkeypatch):
    assert _capture_request_timeout(monkeypatch) == _REQUEST_TIMEOUT_S


def test_session_keeps_a_shorter_timeout(monkeypatch):
    # A caller asking for less than the cap should not be raised up to it.
    assert _capture_request_timeout(monkeypatch, timeout=1.0) == 1.0


# ---- Fetcher QThread behaviour (signals + cancel/stop) ----
#
# These exercise the _TickerFetcher hierarchy end to end: the cancel flag, the
# refactored signal emission on the subclasses, and stop_fetcher's teardown
# contract. The network is stubbed out so they're fast and deterministic.

from PySide6.QtCore import QEventLoop, QTimer


def _run_to_finish(fetcher, timeout_ms=5000):
    """Start the fetcher and pump the event loop until it emits ``finished``."""
    loop = QEventLoop()
    fetcher.finished.connect(loop.quit)
    guard = QTimer()
    guard.setSingleShot(True)
    guard.timeout.connect(loop.quit)
    guard.start(timeout_ms)
    fetcher.start()
    loop.exec()
    assert fetcher.isFinished(), "fetcher did not finish within the timeout"


def test_price_fetcher_emits_prices_and_flags_failures(qapp, monkeypatch):
    monkeypatch.setattr(prices, "_make_session", lambda: object())

    def fake_fetch(yf, ticker, session):
        if ticker == "BAD":
            raise RuntimeError("network down")
        return Quote(123.45, "USD") if ticker == "AAPL" else None

    monkeypatch.setattr(PriceFetcher, "_fetch_price", staticmethod(fake_fetch))

    fetcher = PriceFetcher(["AAPL", "DELISTED", "BAD"])
    prices_out: dict = {}
    partials: list = []
    fetcher.prices_ready.connect(prices_out.update)
    fetcher.partial_error.connect(partials.extend)
    _run_to_finish(fetcher)

    # A real value, a legit no-data None (ok), and an errored ticker (None + flagged).
    assert prices_out == {"AAPL": Quote(123.45, "USD"), "DELISTED": None, "BAD": None}
    assert partials == ["BAD"]


def test_tip_fetcher_emits_and_marks_failures(qapp, monkeypatch):
    import yfinance

    monkeypatch.setattr(prices, "_make_session", lambda: object())
    # run() builds yf.Ticker(symbol, session=...) and hands it to _fetch_one;
    # stub both so no network is touched and the symbol is recoverable.
    monkeypatch.setattr(
        yfinance, "Ticker", lambda t, session=None: types.SimpleNamespace(ticker=t)
    )

    def fake_one(ticker_obj):
        sym = ticker_obj.ticker
        if sym == "BAD":
            return True, None
        if sym == "NOCOVER":
            return False, {"action": None, "target": None, "count": None}
        return False, {"action": "Buy", "target": 200.0, "count": 7}

    monkeypatch.setattr(TipFetcher, "_fetch_one", staticmethod(fake_one))

    fetcher = TipFetcher(["AAPL", "NOCOVER", "BAD"])
    tips_out: dict = {}
    partials: list = []
    fetcher.tips_ready.connect(tips_out.update)
    fetcher.partial_error.connect(partials.extend)
    _run_to_finish(fetcher)

    assert tips_out["AAPL"] == {"action": "Buy", "target": 200.0, "count": 7, "currency": "USD"}
    assert tips_out["NOCOVER"] == {"action": None, "target": None, "count": None, "currency": "USD"}
    # An errored ticker is named in the partial-failure list and left out of the
    # result, so nothing downstream can write its blanks over stored data.
    assert "BAD" not in tips_out
    assert partials == ["BAD"]


def test_tip_fetcher_only_looks_up_a_currency_for_foreign_listings(qapp, monkeypatch):
    import yfinance

    looked_up: list = []

    class _Ticker:
        def __init__(self, symbol, session=None):
            self.ticker = symbol

        @property
        def fast_info(self):
            looked_up.append(self.ticker)
            return types.SimpleNamespace(currency="GBp")

    monkeypatch.setattr(prices, "_make_session", lambda: object())
    monkeypatch.setattr(yfinance, "Ticker", _Ticker)
    monkeypatch.setattr(TipFetcher, "_fetch_one", staticmethod(
        lambda t: (False, {"action": "Buy", "target": 200.0, "count": 7})))

    fetcher = TipFetcher(["AAPL", "BRK.B", "VOD.L"])
    tips_out: dict = {}
    fetcher.tips_ready.connect(tips_out.update)
    _run_to_finish(fetcher)

    assert looked_up == ["VOD.L"]  # an extra network request, so not for the others
    assert {t: d["currency"] for t, d in tips_out.items()} == {
        "AAPL": "USD", "BRK.B": "USD", "VOD.L": "GBp"}


def test_cancelled_before_start_emits_no_results(qapp, monkeypatch):
    monkeypatch.setattr(prices, "_make_session", lambda: object())
    monkeypatch.setattr(PriceFetcher, "_fetch_price", staticmethod(lambda yf, t, s: 1.0))

    fetcher = PriceFetcher(["AAPL", "MSFT"])
    fetcher.cancel()  # the loop's top-of-iteration guard must short-circuit
    emitted: list = []
    fetcher.prices_ready.connect(emitted.append)
    _run_to_finish(fetcher)

    assert emitted == []


def test_stop_fetcher_cancels_a_running_fetch(qapp, monkeypatch):
    monkeypatch.setattr(prices, "_make_session", lambda: object())
    started: list = []

    def slow_fetch(yf, ticker, session):
        started.append(ticker)
        time.sleep(0.02)
        return 1.0

    monkeypatch.setattr(PriceFetcher, "_fetch_price", staticmethod(slow_fetch))

    fetcher = PriceFetcher([f"T{i}" for i in range(200)])
    fetcher.start()

    deadline = time.monotonic() + 10
    while not started and time.monotonic() < deadline:
        time.sleep(0.001)
    assert started, "worker never started"

    stop_fetcher(fetcher)  # cancels and waits for the run loop to unwind

    assert fetcher.isFinished()
    assert len(started) < 200  # stopped well before processing every ticker


def test_cancel_fetcher_returns_without_waiting(qapp, monkeypatch):
    monkeypatch.setattr(prices, "_make_session", lambda: object())
    started: list = []

    def slow_fetch(yf, ticker, session):
        started.append(ticker)
        time.sleep(0.3)
        return None

    monkeypatch.setattr(PriceFetcher, "_fetch_price", staticmethod(slow_fetch))
    fetchers = [PriceFetcher(["A", "B"]), PriceFetcher(["C", "D"])]
    for fetcher in fetchers:
        fetcher.start()
    deadline = time.monotonic() + 10
    while len(started) < 2 and time.monotonic() < deadline:
        time.sleep(0.001)

    for fetcher in fetchers:
        cancel_fetcher(fetcher)
    # Neither has unwound yet: cancelling only sets the flag.
    assert all(f.isRunning() for f in fetchers)
    for fetcher in fetchers:
        stop_fetcher(fetcher)

    assert all(f.isFinished() for f in fetchers)
    # Each stopped after its in-flight ticker. Cancelled one at a time, the
    # second fetcher would have gone on to "D" while the first unwound.
    assert sorted(started) == ["A", "C"]


def test_cancel_fetcher_safe_on_none():
    cancel_fetcher(None)  # must not raise


def test_stop_fetcher_safe_on_none_and_not_running(qapp):
    stop_fetcher(None)  # must not raise
    fetcher = PriceFetcher(["AAPL"])  # never started
    stop_fetcher(fetcher)  # isRunning() is False -> no-op, must not raise
