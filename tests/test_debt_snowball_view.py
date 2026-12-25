"""Behavioral tests for the Debt Snowball tab.

The results panel is a computed snapshot of the debts, the extra payment and the
one-time payments, so every one of those changing must either redo it or remove
it — a stale "Debt-free: ..." reads as current.
"""

from decimal import Decimal

import pytest
from PySide6.QtWidgets import QMessageBox, QTableWidget

from financeguru.models.debt import Debt
from financeguru.repositories import debts as debt_repo
from financeguru.snowball import PayoffPlan
from financeguru.views import debt_snowball_view
from financeguru.views.debt_dialog import DebtDialog
from financeguru.views.debt_snowball_view import DebtSnowballView


def _add(name="Card", balance="1000", rate="10", minimum="100") -> Debt:
    debt = Debt(id=0, name=name, balance=Decimal(balance), interest_rate=Decimal(rate),
                minimum_payment=Decimal(minimum), notes=None)
    debt.id = debt_repo.add(debt)
    return debt


@pytest.fixture
def make_view(qapp, temp_db):
    views = []

    def make() -> DebtSnowballView:
        views.append(DebtSnowballView())
        return views[-1]

    yield make
    for view in views:
        view.deleteLater()
    qapp.processEvents()


def _summary(view) -> str:
    return view._result_summary(view._snowball_box).text()


def _result_balances(view) -> list[str]:
    table = view._result_table(view._snowball_box)
    return [table.item(r, 2).text() for r in range(table.rowCount())]


def _select(view, name: str) -> None:
    table = view._debt_table
    table.selectRow(next(r for r in range(table.rowCount()) if table.item(r, 0).text() == name))


# ── Results stay in step with their inputs ──────────────────────────────────

def test_refresh_recalculates_results_when_a_debt_changed(make_view):
    debt = _add()
    view = make_view()
    view._on_calculate()
    assert _result_balances(view) == ["$1,000.00"]
    before = _summary(view)

    # Same path as a DB restore or an edit: the row changes, then refresh().
    debt.balance = Decimal("5000")
    debt_repo.update(debt)
    view.refresh()

    assert _result_balances(view) == ["$5,000.00"]
    assert _summary(view) != before


def test_changing_the_extra_payment_recalculates(make_view):
    _add()
    view = make_view()
    view._on_calculate()
    assert view._plans["Snowball"].total_months == 11
    view._extra.setValue(400)
    assert view._plans["Snowball"].total_months == 3
    assert view._schedule_table.rowCount() == 3


def test_adding_and_removing_a_lump_sum_recalculates(make_view):
    _add()
    view = make_view()
    view._on_calculate()
    view._lump_amount.setValue(900)
    view._on_add_lump()
    assert view._plans["Snowball"].total_months == 2

    view._lump_table.selectRow(0)
    view._on_remove_lump()
    assert view._plans["Snowball"].total_months == 11


def test_changes_do_not_open_the_results_before_calculate(make_view):
    _add()
    view = make_view()
    view._extra.setValue(50)
    view.refresh()
    assert view._results_frame.isHidden()
    assert view._plans == {}


def test_results_are_cleared_once_no_debts_remain(make_view):
    debt = _add()
    view = make_view()
    view._on_calculate()
    assert not view._results_frame.isHidden()

    debt_repo.delete(debt.id)
    view.refresh()

    assert view._results_frame.isHidden()
    assert view._plans == {}
    assert view._schedule_table.rowCount() == 0


def test_an_unaffordable_plan_renders_instead_of_raising(make_view):
    _add(balance="300000", rate="100", minimum="0")
    view = make_view()
    view._on_calculate()
    assert "50-year cap" in _summary(view)
    assert "saves" not in view._comparison.text()


def test_refilling_a_long_visible_schedule_does_not_re_measure_every_cell(make_view, qapp, monkeypatch):
    # Typing in the extra-payment box refills the schedule on every keystroke.
    # With auto-sized columns left on, 600 visible rows took over five seconds.
    _add(balance="300000", rate="20", minimum="10")
    view = make_view()
    view.show()
    view._on_calculate()
    qapp.processEvents()
    table = view._schedule_table
    header = table.horizontalHeader()
    modes, set_item = set(), table.setItem

    def spy(row, column, item):
        modes.add(header.sectionResizeMode(0))
        set_item(row, column, item)

    monkeypatch.setattr(table, "setItem", spy)
    view._extra.setValue(5)

    assert table.rowCount() == 600
    assert modes == {header.ResizeMode.Interactive}
    assert header.sectionResizeMode(0) == header.ResizeMode.ResizeToContents
    assert header.sectionResizeMode(2) == header.ResizeMode.Stretch


# ── Recommendation wording ──────────────────────────────────────────────────

def _plan(strategy: str, interest: str, months: int, capped: bool = False) -> PayoffPlan:
    return PayoffPlan(strategy=strategy, debt_results=[], debt_order=[], schedule=[],
                      total_months=months, total_interest=Decimal(interest), capped=capped)


@pytest.mark.parametrize(("snow", "aval", "expected"), [
    # Sub-dollar gaps are rounding, never a reason to prefer one strategy.
    (("100.00", 10), ("100.00", 10), "same total cost"),
    (("100.00", 10), ("100.40", 10), "same total cost"),
    (("100.00", 11), ("100.00", 10), "Avalanche pays off 1 month sooner"),
    (("100.00", 10), ("100.40", 11), "Snowball pays off 1 month sooner"),
    (("150.00", 12), ("100.00", 10), "Avalanche saves $50.00 in interest vs Snowball"),
])
def test_comparison_wording(make_view, snow, aval, expected):
    view = make_view()
    view._fill_comparison(_plan("Snowball", *snow), _plan("Avalanche", *aval))
    text = view._comparison.text()
    assert expected in text
    assert "$0." not in text


def test_comparison_does_not_claim_savings_for_a_capped_plan(make_view):
    view = make_view()
    view._fill_comparison(_plan("Snowball", "900000", 600, True), _plan("Avalanche", "800000", 600, True))
    assert "Neither strategy" in view._comparison.text()

    view._fill_comparison(_plan("Snowball", "900000", 600, True), _plan("Avalanche", "80000", 580))
    assert view._comparison.text().startswith("Only Avalanche")


# ── Selection ───────────────────────────────────────────────────────────────

def test_refresh_keeps_the_same_debt_selected_when_rows_move(make_view, monkeypatch):
    card = _add("Card", balance="1000")
    _add("Loan", balance="9000")
    view = make_view()
    _select(view, "Card")

    card.balance = Decimal("20000")  # listed by balance, so Card moves to the top
    debt_repo.update(card)
    view.refresh()

    assert view._selected_debt().name == "Card"

    monkeypatch.setattr(debt_snowball_view.QMessageBox, "question",
                        lambda *a, **k: QMessageBox.StandardButton.Yes)
    view._on_delete()
    assert [d.name for d in debt_repo.get_all()] == ["Loan"]
    assert view._selected_debt() is None
    assert not view._btn_delete.isEnabled()


def test_only_one_debt_or_lump_sum_can_be_selected(make_view):
    view = make_view()
    for table in (view._debt_table, view._lump_table):
        assert table.selectionMode() == QTableWidget.SelectionMode.SingleSelection


# ── Amount limits ───────────────────────────────────────────────────────────

def test_a_large_minimum_payment_survives_an_untouched_edit(qapp, temp_db):
    # The spin box clamps to its own maximum, so a low cap rewrote the value.
    debt = _add(balance="5000000", minimum="150000")
    dialog = DebtDialog(None, debt)
    assert dialog.debt().minimum_payment == Decimal("150000.00")
    dialog.deleteLater()
