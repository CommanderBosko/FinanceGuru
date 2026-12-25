"""Behavioural tests for the Stocks tab: fetch lifecycle, prices and totals.

The first test covers a QThread-lifecycle race. The toolbar's "Refresh Prices" button disables itself while a PriceFetcher
QThread is in flight, but the row context menu's "Refresh Prices" entry
(registered with needs_selection=False in attach_row_menu) wires straight to
the same _on_refresh handler with no such guard. Without a re-entrancy check,
triggering it again mid-fetch would deleteLater() a QThread that isRunning()
— the exact "QThread destroyed while still running" crash stop_fetcher()
elsewhere in the app exists to avoid.

It drives a real PriceFetcher (network call stubbed out, like test_prices.py
does) so isRunning() reflects genuine thread state rather than a mock.
"""

import time
from decimal import Decimal

import pytest
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QDialog, QMessageBox

from financeguru import prices
from financeguru.models.currency_rates import CurrencyRates
from financeguru.models.stock import Stock
from financeguru.prices import PriceFetcher, Quote, stop_fetcher
from financeguru.repositories import currency_rates as rates_repo
from financeguru.repositories import snapshots as snapshot_repo
from financeguru.repositories import stocks as stock_repo
from financeguru.views.stock_dialog import StockDialog
from financeguru.views.stocks_view import StocksView


def test_context_menu_refresh_is_noop_while_fetch_in_flight(qapp, temp_db, monkeypatch):
    stock_repo.add(Stock(ticker="AAPL", shares=Decimal("10"),
                         purchase_price=Decimal("100"), purchase_date="2025-01-01"))

    monkeypatch.setattr(prices, "_make_session", lambda: object())
    started: list = []

    def slow_fetch(yf, ticker, session):
        started.append(ticker)
        time.sleep(0.05)
        return Quote(1.0, "USD")

    monkeypatch.setattr(PriceFetcher, "_fetch_price", staticmethod(slow_fetch))

    view = StocksView()
    try:
        view._on_refresh()  # toolbar-button path: starts the real fetch

        deadline = time.monotonic() + 5
        while not started and time.monotonic() < deadline:
            time.sleep(0.001)
        assert started, "fetcher never started"

        first_fetcher = view._fetcher
        assert first_fetcher.isRunning()
        assert not view._btn_refresh.isEnabled()

        # Simulate the row context menu's "Refresh Prices" entry firing while
        # the toolbar button is disabled and a fetch is still in flight.
        view._on_refresh()

        # Must be a no-op: same fetcher instance, still running, not torn down.
        assert view._fetcher is first_fetcher
        assert view._fetcher.isRunning()
        assert view._btn_refresh.text() == "Fetching…"

        stop_fetcher(view._fetcher)
    finally:
        view.deleteLater()
        qapp.processEvents()


# --- Prices, totals and currencies ------------------------------------------

@pytest.fixture
def make_view(qapp, temp_db):
    """Build a StocksView over `(ticker, shares, cost)` positions."""
    views = []

    def make(*positions):
        for ticker, shares, cost in positions:
            stock_repo.add(Stock(ticker=ticker, shares=Decimal(shares),
                                 purchase_price=Decimal(cost), purchase_date="2025-01-01"))
        views.append(StocksView())
        return views[-1]

    yield make
    for view in views:
        view.deleteLater()
    qapp.processEvents()


def _cells(view, ticker):
    table = view._table
    row = next(r for r in range(table.rowCount()) if table.item(r, 0).text() == ticker)
    return [table.item(row, col) for col in range(table.columnCount())]


def test_total_gain_ignores_the_cost_of_unpriced_positions(make_view):
    view = make_view(("AAPL", 10, 100))
    view._prices = {"AAPL": Decimal("110")}
    stock_repo.add(Stock(ticker="MSFT", shares=Decimal("10"),
                         purchase_price=Decimal("400"), purchase_date="2025-01-01"))
    view.refresh()

    # Used to read $-3,900.00 (-78.00%), with every priced position in profit.
    assert "Cost basis: $5,000.00" in view._footer.text()
    assert "Total gain/loss: $+100.00 (+10.00%)" in view._footer.text()
    assert "leave out positions with no price: MSFT" in view._footer.text()


def test_footer_has_no_caveats_when_everything_is_freshly_priced(make_view):
    view = make_view(("AAPL", 10, 100))
    view._on_prices_ready({"AAPL": Quote(110.0, "USD")})
    assert view._footer.text() == (
        "Cost basis: $1,000.00   |   Market value: $1,100.00   |   "
        "Total gain/loss: $+100.00 (+10.00%)")


def test_saved_prices_are_shown_with_their_date_after_a_restart(make_view):
    make_view(("AAPL", 10, 100))
    stock_repo.set_last_prices({"AAPL": Decimal("110")}, "2026-12-01")

    view = make_view()  # a fresh session: nothing fetched yet

    assert _cells(view, "AAPL")[4].text() == "$110.00"
    assert "2026-12-01" in _cells(view, "AAPL")[4].toolTip()
    assert "Saved prices as of 2026-12-01: AAPL" in view._footer.text()
    assert "Total gain/loss: $+100.00 (+10.00%)" in view._footer.text()


def test_a_failed_refresh_keeps_the_price_that_was_showing(make_view):
    view = make_view(("AAPL", 10, 100), ("MSFT", 10, 400))
    view._on_prices_ready({"AAPL": Quote(110.0, "USD"), "MSFT": Quote(410.0, "USD")})
    view._on_prices_ready({"AAPL": Quote(111.0, "USD"), "MSFT": None})
    assert _cells(view, "AAPL")[4].text() == "$111.00"
    assert _cells(view, "MSFT")[4].text() == "$410.00"


def test_foreign_quotes_are_converted_before_they_are_shown_or_stored(make_view):
    rates_repo.save(CurrencyRates("USD", {
        "USD": Decimal("1"), "GBP": Decimal("0.8"), "JPY": Decimal("150")}, "2026-12-24"))
    view = make_view(("VOD.L", 100, 1), ("7203.T", 1, 20))
    view._on_prices_ready({"VOD.L": Quote(127.0, "GBp"), "7203.T": Quote(3540.0, "JPY")})

    assert _cells(view, "VOD.L")[4].text() == "$1.59"     # 127 pence, not $127
    assert _cells(view, "7203.T")[4].text() == "$23.60"
    assert {s.ticker: s.last_price for s in stock_repo.get_all()} == {
        "VOD.L": Decimal("1.5875"), "7203.T": Decimal("23.6")}
    assert snapshot_repo.capture().stock_value == Decimal("182.35")


def test_a_quote_with_no_exchange_rate_is_unpriced_and_says_why(make_view):
    view = make_view(("AAPL", 10, 100), ("KFH.KW", 10, 2))
    # What the old code stored for it: dinars passed off as dollars.
    stock_repo.set_last_prices({"KFH.KW": Decimal("0.75")}, "2026-12-01")
    view._on_prices_ready({"AAPL": Quote(110.0, "USD"), "KFH.KW": Quote(0.76, "KWD")})

    cell = _cells(view, "KFH.KW")[4]
    assert cell.text() == "—"
    assert "KWD" in cell.toolTip()
    assert "KFH.KW: no exchange rate from KWD to US dollars" in view._footer.text()
    assert {s.ticker: s.last_price for s in stock_repo.get_all()}["KFH.KW"] is None


def test_price_failure_message_names_a_wrong_symbol_as_a_possible_cause(make_view, monkeypatch):
    shown: list = []
    monkeypatch.setattr(QMessageBox, "warning", lambda *args: shown.append(args[2]))
    make_view()._on_partial_error(["ZZZZ"])
    assert "ZZZZ" in shown[0] and "network" in shown[0] and "symbol" in shown[0]


# --- Selection and dialogs ---------------------------------------------------

def test_selection_stays_on_the_position_when_rows_shift(make_view):
    view = make_view(("MSFT", 1, 1), ("TSLA", 1, 1))
    view._table.selectRow(0)
    assert view._selected_stock().ticker == "MSFT"
    stock_repo.add(Stock(ticker="AAPL", shares=Decimal("1"),
                         purchase_price=Decimal("1"), purchase_date="2025-01-01"))
    view.refresh()  # AAPL now sits in the row MSFT was in
    assert view._selected_stock().ticker == "MSFT"
    view._table.selectRow(2)
    assert len({i.row() for i in view._table.selectedItems()}) == 1


def test_closed_dialogs_are_freed(make_view, monkeypatch):
    monkeypatch.setattr(StockDialog, "exec", lambda self: 0)
    view = make_view(("AAPL", 1, 1))
    view._table.selectRow(0)
    for _ in range(3):
        view._on_add()
        view._on_edit()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert view.findChildren(QDialog) == []


def test_cancel_threads_is_safe_with_no_fetch_running(make_view):
    make_view().cancel_threads()
