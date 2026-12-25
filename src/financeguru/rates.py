"""Live exchange-rate fetch (network I/O) for the Currency Converter tab.

Frankfurter (https://frankfurter.dev) is a free, keyless, ECB-based rates
API — no session/impersonation dance like prices.py's yfinance+curl_cffi setup
is needed here, so a plain ``urllib`` call bounded by a socket timeout is
enough. One request (``/latest?from=<base>``) returns the full rate table, so
the converter never needs a second fetch just because the user picked a
different currency pair.

Two things the plain-urlopen version got wrong in practice, found by actually
hitting the API rather than trusting the docs:
  - The old ``api.frankfurter.app`` host now 301s to ``api.frankfurter.dev/v1``
    — call the v1 host directly rather than eating a redirect every request.
  - Cloudflare (fronting that host) 403s the default ``Python-urllib/x.y``
    User-Agent as a bot signature; a real UA string is required.
"""

import json
import sys
import time
import traceback
from decimal import Decimal

from PySide6.QtCore import QThread, Signal

from financeguru.models.currency_rates import usable_rates

_FRANKFURTER_URL = "https://api.frankfurter.dev/v1/latest?from={base}"
_USER_AGENT = "FinanceGuru/1.0 (+https://github.com/CommanderBosko/FinanceGuru)"

# Socket timeout (connect + each read), in seconds.
_REQUEST_TIMEOUT_S = 8.0

# Limits on the response as a whole. The socket timeout restarts with every read,
# so on its own a server trickling out bytes could hold the thread indefinitely.
# A real table is about 1 KB.
_TOTAL_TIMEOUT_S = 15.0
_MAX_RESPONSE_BYTES = 1024 * 1024

# How long stop_fetcher() waits for an in-flight fetch to unwind before giving
# up on it: the request is bounded by the socket cap above, plus headroom.
_STOP_WAIT_MS = int(_REQUEST_TIMEOUT_S * 1000) + 1000

# Shown to the user on any fetch failure; the raw exception (host, proxy
# details) is logged to stderr instead, matching prices.py's convention.
_FETCH_ERROR_MSG = "Could not fetch exchange rates. Check your connection and try again."


class RatesFetcher(QThread):
    """Fetches every rate relative to ``base`` in a single background request."""

    rates_ready = Signal(dict, str)  # {code: Decimal}, rate date ("YYYY-MM-DD")
    fetch_error = Signal(str)

    def __init__(self, base: str, parent=None):
        super().__init__(parent)
        self._base = base
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def run(self) -> None:
        import urllib.request  # deferred: keeps import cost off the GUI thread's startup path

        try:
            url = _FRANKFURTER_URL.format(base=self._base)
            request = urllib.request.Request(url, headers={"User-Agent": _USER_AGENT})
            deadline = time.monotonic() + _TOTAL_TIMEOUT_S
            with urllib.request.urlopen(
                request, timeout=_REQUEST_TIMEOUT_S, context=_ssl_context()
            ) as resp:
                body = self._read(resp, deadline)
            if self._cancelled:
                return
            payload = json.loads(body.decode("utf-8"))
            rates = usable_rates(payload["rates"])
            if not rates:
                raise ValueError("the response contains no usable rate")
            rates[self._base] = Decimal("1")  # Frankfurter omits the base from its own table
            self.rates_ready.emit(rates, str(payload.get("date") or ""))
        except Exception:
            if self._cancelled:
                return
            traceback.print_exc(file=sys.stderr)
            self.fetch_error.emit(_FETCH_ERROR_MSG)

    def _read(self, resp, deadline: float) -> bytes:
        body = bytearray()
        # read1() returns after a single socket read, so cancellation and the
        # limits are checked between reads; read() would block until the end.
        while not self._cancelled and (chunk := resp.read1(65536)):
            body += chunk
            if len(body) > _MAX_RESPONSE_BYTES:
                raise ValueError("the response is too large")
            if time.monotonic() > deadline:
                raise TimeoutError("the response took too long")
        return bytes(body)


def _ssl_context():
    """The platform's trusted CAs plus certifi's.

    The Python inside a frozen macOS build looks for OpenSSL's CA file at a path
    that only exists on the build machine, which would fail every request.
    """
    import ssl

    import certifi

    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())
    return context


def cancel_fetcher(fetcher: "RatesFetcher | None") -> None:
    """Ask an in-flight fetch to stop, without waiting for it.

    Lets a closing window cancel every fetcher before it waits on any of them,
    so the waits overlap instead of adding up. Follow with stop_fetcher().
    """
    if fetcher is not None:
        fetcher.cancel()


def stop_fetcher(fetcher: "RatesFetcher | None") -> None:
    """Cancel an in-flight fetch and block until it unwinds. Safe to call with
    None or a fetcher that isn't running.

    Cancelling takes effect between reads, each bounded by the socket timeout,
    but DNS resolution (getaddrinfo) has no timeout of its own and can hang past
    it on a misbehaving resolver. So, same as prices.py's stop_fetcher, the
    bounded wait falls back to an unbounded one rather than risk "QThread
    destroyed while still running" aborting the process on quit.
    """
    cancel_fetcher(fetcher)
    if fetcher is not None and fetcher.isRunning():
        if not fetcher.wait(_STOP_WAIT_MS):
            fetcher.wait()
