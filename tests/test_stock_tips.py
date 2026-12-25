from decimal import Decimal

from financeguru.models.stock_tip import StockTip
from financeguru.repositories import stock_tips


def _tip(id: int = 0, ticker: str = "NVDA", action: str = "Buy",
         target_price: Decimal | None = Decimal("1200.00"), confidence: int = 4,
         notes: str | None = "AI tailwind",
         added_date: str = "2026-06-01") -> StockTip:
    return StockTip(id=id, ticker=ticker, action=action,
                    target_price=target_price, confidence=confidence,
                    notes=notes, added_date=added_date)


def test_add_and_round_trip():
    new_id = stock_tips.add(_tip())
    assert new_id

    rows = stock_tips.get_all()
    assert len(rows) == 1
    t = rows[0]
    assert t.ticker == "NVDA"
    assert t.action == "Buy"
    assert t.target_price == Decimal("1200.00")
    assert isinstance(t.target_price, Decimal)
    assert t.confidence == 4
    # Analyst columns default to NULL until a fetch fills them.
    assert t.analyst_action is None
    assert t.analyst_target is None
    assert t.analyst_count is None


def test_null_target_price_preserved_as_none():
    stock_tips.add(_tip(ticker="WATCH", action="Watch", target_price=None))
    t = stock_tips.get_all()[0]
    assert t.target_price is None


def test_get_all_orders_by_ticker():
    stock_tips.add(_tip(ticker="ZM"))
    stock_tips.add(_tip(ticker="AMD"))
    assert [t.ticker for t in stock_tips.get_all()] == ["AMD", "ZM"]


def test_update_preserves_added_date_and_changes_fields():
    tid = stock_tips.add(_tip())
    stock_tips.update(_tip(id=tid, action="Hold", target_price=Decimal("1100.00"),
                           confidence=2, notes="cooling off"))
    t = stock_tips.get_all()[0]
    assert t.action == "Hold"
    assert t.target_price == Decimal("1100.00")
    assert t.confidence == 2
    assert t.added_date == "2026-06-01"


def test_update_analyst_data():
    tid = stock_tips.add(_tip())
    stock_tips.update_analyst_data(tid, action="Strong Buy", target=1300.0,
                                   count=42, updated="2026-06-10")
    t = stock_tips.get_all()[0]
    assert t.analyst_action == "Strong Buy"
    assert t.analyst_target == Decimal("1300.0")
    assert t.analyst_count == 42
    assert t.analyst_updated == "2026-06-10"


def test_delete():
    tid = stock_tips.add(_tip())
    stock_tips.delete(tid)
    assert stock_tips.get_all() == []


def test_update_leaves_newer_analyst_data_alone():
    tid = stock_tips.add(_tip())
    # What an edit dialog opened now would carry around...
    stock_tips.update_analyst_data(tid, "Buy", 300.0, 10, "2026-06-01 09:00 UTC")
    opened = stock_tips.get_all()[0]
    # ...while a refresh finishes underneath it.
    stock_tips.update_analyst_data(tid, "Sell", 111.0, 40, "2026-06-02 09:00 UTC")

    opened.notes = "just a note"
    stock_tips.update(opened)

    t = stock_tips.get_all()[0]
    assert t.notes == "just a note"
    assert (t.analyst_action, t.analyst_target, t.analyst_count, t.analyst_updated) == (
        "Sell", Decimal("111.0"), 40, "2026-06-02 09:00 UTC")


def test_update_writes_analyst_data_the_dialog_fetched():
    tid = stock_tips.add(_tip())
    tip = stock_tips.get_all()[0]
    tip.analyst_action, tip.analyst_target = "Hold", Decimal("250")
    tip.analyst_count, tip.analyst_updated = 12, "2026-06-03 09:00 UTC"
    stock_tips.update(tip, analyst_fetched=True)
    t = stock_tips.get_all()[0]
    assert (t.id, t.analyst_action, t.analyst_target, t.analyst_count) == (
        tid, "Hold", Decimal("250"), 12)
