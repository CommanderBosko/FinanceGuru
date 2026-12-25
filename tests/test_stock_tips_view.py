"""Behavioural tests for the Stock Tips tab: fetch lifecycle, filter, refresh results.

The first test covers a QThread-lifecycle race. It mirrors test_stocks_view.py: the toolbar's "Refresh Analyst Data" button
disables itself while a TipFetcher QThread is in flight, but the row context
menu's "Refresh Analyst Data" entry (needs_selection=False) wires straight to
the same _on_refresh handler with no such guard. Without a re-entrancy check,
triggering it again mid-fetch would deleteLater() a QThread that isRunning()
— the exact "QThread destroyed while still running" crash stop_fetcher()
elsewhere in the app exists to avoid.
"""

import time
import types
from decimal import Decimal

import pytest
import yfinance
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QDialog

from financeguru import prices
from financeguru.models.currency_rates import CurrencyRates
from financeguru.models.stock_tip import StockTip
from financeguru.prices import TipFetcher, stop_fetcher
from financeguru.repositories import currency_rates as rates_repo
from financeguru.repositories import stock_tips as tips_repo
from financeguru.views.stock_tip_dialog import StockTipDialog
from financeguru.views.stock_tips_view import StockTipsView


def test_context_menu_refresh_is_noop_while_fetch_in_flight(qapp, temp_db, monkeypatch):
    tips_repo.add(StockTip(id=0, ticker="NVDA", action="Buy",
                           target_price=Decimal("180.00"), confidence=4,
                           notes=None, added_date="2026-01-01"))

    monkeypatch.setattr(prices, "_make_session", lambda: object())
    # run() builds yf.Ticker(symbol, session=...) and hands it to _fetch_one;
    # stub both so no network is touched, mirroring test_prices.py.
    monkeypatch.setattr(
        yfinance, "Ticker", lambda t, session=None: types.SimpleNamespace(ticker=t)
    )
    started: list = []

    def slow_fetch_one(ticker_obj):
        started.append(ticker_obj.ticker)
        time.sleep(0.05)
        return False, {"action": "Buy", "target": 180.0, "count": 5}

    monkeypatch.setattr(TipFetcher, "_fetch_one", staticmethod(slow_fetch_one))

    view = StockTipsView()
    try:
        view._on_refresh()  # toolbar-button path: starts the real fetch

        deadline = time.monotonic() + 5
        while not started and time.monotonic() < deadline:
            time.sleep(0.001)
        assert started, "fetcher never started"

        first_fetcher = view._fetcher
        assert first_fetcher.isRunning()
        assert not view._btn_refresh.isEnabled()

        # Simulate the row context menu's "Refresh Analyst Data" entry firing
        # while the toolbar button is disabled and a fetch is still in flight.
        view._on_refresh()

        # Must be a no-op: same fetcher instance, still running, not torn down.
        assert view._fetcher is first_fetcher
        assert view._fetcher.isRunning()
        assert view._btn_refresh.text() == "Fetching…"

        stop_fetcher(view._fetcher)
    finally:
        view.deleteLater()
        qapp.processEvents()


# --- Global month filter (added_date) ----------------------------------------
# Stock Tips previously had zero month filtering; the global month selector in
# MainWindow now drives it via select_month()/select_all(), filtering by each
# tip's own added_date. Unlike Bills/Payments/etc., Stock Tips doesn't
# contribute to the global month list (see StockTipsView — no month_keys()).


def test_defaults_to_all_and_shows_everything(qapp, temp_db):
    tips_repo.add(StockTip(id=0, ticker="NVDA", action="Buy", target_price=Decimal("180.00"),
                           confidence=4, notes=None, added_date="2026-01-01"))
    tips_repo.add(StockTip(id=0, ticker="AAPL", action="Hold", target_price=Decimal("200.00"),
                           confidence=3, notes=None, added_date="2026-06-15"))
    view = StockTipsView()
    try:
        assert view._current_key is None
        assert view._table.rowCount() == 2
    finally:
        view.deleteLater()
        qapp.processEvents()


def test_select_month_filters_by_added_date(qapp, temp_db):
    tips_repo.add(StockTip(id=0, ticker="NVDA", action="Buy", target_price=Decimal("180.00"),
                           confidence=4, notes=None, added_date="2026-01-01"))
    tips_repo.add(StockTip(id=0, ticker="AAPL", action="Hold", target_price=Decimal("200.00"),
                           confidence=3, notes=None, added_date="2026-06-15"))
    view = StockTipsView()
    try:
        view.select_month(2026, 1)
        assert view._table.rowCount() == 1
        assert view._table.item(0, 0).text() == "NVDA"

        view.select_month(2026, 6)
        assert view._table.rowCount() == 1
        assert view._table.item(0, 0).text() == "AAPL"

        view.select_all()
        assert view._table.rowCount() == 2
    finally:
        view.deleteLater()
        qapp.processEvents()


def test_select_month_with_no_matching_tips_shows_an_empty_table(qapp, temp_db):
    # Accepted per the Project Brief: a globally-selected month with no
    # relevant data for this tab is an empty state, not a bug.
    tips_repo.add(StockTip(id=0, ticker="NVDA", action="Buy", target_price=Decimal("180.00"),
                           confidence=4, notes=None, added_date="2026-01-01"))
    view = StockTipsView()
    try:
        view.select_month(2026, 12)
        assert view._table.rowCount() == 0
    finally:
        view.deleteLater()
        qapp.processEvents()


# --- Analyst refresh results --------------------------------------------------

@pytest.fixture
def view_with(qapp, temp_db):
    """Build a StockTipsView over tickers that already have analyst data stored."""
    views = []

    def make(*tickers):
        for ticker in tickers:
            tid = tips_repo.add(StockTip(id=0, ticker=ticker, action="Buy", target_price=None,
                                         confidence=3, notes=None, added_date="2026-01-01"))
            tips_repo.update_analyst_data(tid, "Buy", 250.0, 40, "2026-01-02 09:00 UTC")
        views.append(StockTipsView())
        return views[-1]

    yield make
    for view in views:
        view.deleteLater()
    qapp.processEvents()


def _stored():
    return {t.ticker: (t.analyst_action, t.analyst_target, t.analyst_count, t.analyst_updated)
            for t in tips_repo.get_all()}


def test_tickers_missing_from_a_refresh_keep_their_stored_analyst_data(view_with):
    # Failed fetches and tips added mid-fetch both arrive as "not in the result".
    view = view_with("AAPL", "NVDA")
    view._on_tips_ready({"AAPL": {"action": "Hold", "target": 300.0, "count": 5, "currency": "USD"}})

    stored = _stored()
    assert stored["AAPL"][:3] == ("Hold", Decimal("300.0"), 5)
    assert stored["NVDA"] == ("Buy", Decimal("250.0"), 40, "2026-01-02 09:00 UTC")


def test_genuinely_absent_coverage_still_clears_old_analyst_data(view_with):
    view = view_with("AAPL")
    view._on_tips_ready({"AAPL": {"action": None, "target": None, "count": None, "currency": "USD"}})
    assert _stored()["AAPL"][:3] == (None, None, None)


def test_foreign_analyst_targets_are_converted_to_dollars(view_with):
    rates_repo.save(CurrencyRates("USD", {"USD": Decimal("1"), "GBP": Decimal("0.8")}, "2026-12-24"))
    view = view_with("VOD.L", "KFH.KW")
    view._on_tips_ready({
        "VOD.L": {"action": "Buy", "target": 120.0, "count": 9, "currency": "GBp"},
        "KFH.KW": {"action": "Hold", "target": 0.9, "count": 3, "currency": "KWD"},
    })
    stored = _stored()
    assert stored["VOD.L"][:3] == ("Buy", Decimal("1.5"), 9)
    # No rate for dinars: keep the rating, drop the target, and say so.
    assert stored["KFH.KW"][:3] == ("Hold", None, 3)
    assert "No analyst target for KFH.KW: no exchange rate from KWD" in view._status.text()


def test_selection_stays_on_the_tip_when_rows_shift(view_with):
    view = view_with("MSFT", "TSLA")
    view._table.selectRow(0)
    view_with("AAPL")
    view.refresh()
    assert view._selected_tip().ticker == "MSFT"


def test_closed_tip_dialogs_are_freed(view_with, monkeypatch):
    monkeypatch.setattr(StockTipDialog, "exec", lambda self: 0)
    view = view_with("AAPL")
    view._table.selectRow(0)
    for _ in range(3):
        view._on_add()
        view._on_edit()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    assert view.findChildren(QDialog) == []
