"""What the position and tip dialogs hand back to their views."""

from decimal import Decimal

import pytest

from financeguru.models.currency_rates import CurrencyRates
from financeguru.models.stock import Stock
from financeguru.models.stock_tip import StockTip
from financeguru.repositories import currency_rates as rates_repo
from financeguru.views.stock_dialog import StockDialog
from financeguru.views.stock_tip_dialog import StockTipDialog


@pytest.fixture
def dialog(qapp, temp_db):
    dialogs = []

    def make(cls, record=None):
        dialogs.append(cls(None, record))
        return dialogs[-1]

    yield make
    for d in dialogs:
        d.deleteLater()
    qapp.processEvents()


def _tip() -> StockTip:
    return StockTip(id=7, ticker="AAPL", action="Watch", target_price=None, confidence=3,
                    notes=None, added_date="2026-01-01", analyst_action="Buy",
                    analyst_target=Decimal("300"), analyst_count=10,
                    analyst_updated="2026-01-02 09:00 UTC")


def _info(**changes) -> dict:
    return {"action": "Sell", "target": 111.0, "count": 40, "currency": "USD"} | changes


def test_position_notes_survive_an_untouched_edit(dialog):
    notes = "Line one\nLine two\n\nsell if < 90 & <todo> call broker"
    stock = Stock(id=1, ticker="AAPL", shares=Decimal("1"), purchase_price=Decimal("1"),
                  purchase_date="2026-01-01", notes=notes)
    assert dialog(StockDialog, stock).stock().notes == notes


def test_position_price_is_not_clamped_on_edit(dialog):
    # BRK-A-sized prices with room to spare.
    stock = Stock(id=1, ticker="X", shares=Decimal("1"),
                  purchase_price=Decimal("1500000.00"), purchase_date="2026-01-01")
    assert dialog(StockDialog, stock).stock().purchase_price == Decimal("1500000.00")


def test_tip_dialog_only_claims_analyst_data_it_fetched(dialog):
    d = dialog(StockTipDialog, _tip())
    assert not d.analyst_fetched()

    d._on_fetch_done({"AAPL": _info()})
    tip = d.tip()
    assert d.analyst_fetched()
    assert (tip.analyst_action, tip.analyst_target, tip.analyst_count) == ("Sell", Decimal("111.0"), 40)
    assert tip.analyst_updated != "2026-01-02 09:00 UTC"


def test_changing_the_ticker_discards_the_fetched_analyst_data(dialog):
    d = dialog(StockTipDialog)
    d._ticker.setText("AAPL")
    d._on_fetch_done({"AAPL": _info()})
    d._ticker.setText("MSFT")
    assert not d.analyst_fetched()
    assert d.tip().analyst_action is None


def test_tip_dialog_converts_a_foreign_target(dialog):
    rates_repo.save(CurrencyRates("USD", {"USD": Decimal("1"), "GBP": Decimal("0.8")}, "2026-12-24"))
    d = dialog(StockTipDialog)
    d._ticker.setText("VOD.L")
    d._on_fetch_done({"VOD.L": _info(target=120.0, currency="GBp")})
    assert d.tip().target_price == Decimal("1.50")

    d._target.setValue(0)
    d._on_fetch_done({"VOD.L": _info(target=120.0, currency="KWD")})
    assert d.tip().target_price is None
    assert "no exchange rate from KWD" in d._fetch_status.text()


def test_a_failed_fetch_is_not_reported_as_no_coverage(dialog):
    d = dialog(StockTipDialog, _tip())
    d._fetch_btn.setEnabled(False)
    # TipFetcher's order for a failure: a result without the ticker, then the error.
    d._on_fetch_done({})
    d._on_partial_error(["AAPL"])
    assert d._fetch_status.text().startswith("Could not fetch AAPL")
    assert d._fetch_btn.isEnabled()
    assert not d.analyst_fetched()
