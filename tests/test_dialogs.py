"""Opening a record for editing and pressing OK must give back the same record.

Every case here is one where it didn't: text parsed as HTML, an amount clamped to
the dialog's maximum, a date clamped to its minimum, a field dropped on rebuild.
"""

from datetime import date
from decimal import Decimal

import pytest
from PySide6.QtCore import QDate
from PySide6.QtWidgets import QDateEdit, QDialog, QMessageBox

from financeguru.models.bill import Bill
from financeguru.models.goal import Goal
from financeguru.models.income import Income
from financeguru.models.note import Note
from financeguru.models.payment import Payment
from financeguru.repositories import bills, payments
from financeguru.views.bill_dialog import BillDialog
from financeguru.views.goal_dialog import GoalDialog
from financeguru.views.income_dialog import IncomeDialog
from financeguru.views.note_dialog import NoteDialog
from financeguru.views.payment_dialog import PaymentDialog

pytestmark = pytest.mark.usefixtures("qapp")

TEXT = "Line one\nLine two\n\n- item\nspend < 500 & <todo> call bank"


def test_text_survives_an_edit():
    note = Note(id=1, body=TEXT, month_year="2026-06", created_at="2026-06-01T00:00:00")
    assert NoteDialog(note=note).note() == note

    bill = Bill(id=1, name="Rent", amount=Decimal("1200"), due_day=1, notes=TEXT)
    assert BillDialog(bill=bill).bill() == bill

    income = Income(id=1, name="Job", amount=Decimal("10"), pay_date="2026-06-01", notes=TEXT)
    assert IncomeDialog(income=income).income() == income


def test_an_inactive_bill_stays_inactive():
    bill = Bill(id=1, name="Old", amount=Decimal("1"), due_day=1, is_active=False)
    assert BillDialog(bill=bill).bill().is_active is False


def test_a_large_payment_keeps_its_amount():
    payments.add(Payment(amount=Decimal("150000.00"), paid_date="2026-06-01"))
    assert PaymentDialog(payment=payments.get_all()[0]).payment().amount == Decimal("150000.00")


def test_a_goal_past_its_target_keeps_the_target():
    goal = Goal(id=1, name="Trip", price=Decimal("1200"), start_date="2025-08-15",
                target_date="2026-06-30", bill_id=None)
    assert GoalDialog(goal=goal).goal() == goal


def test_a_goal_cannot_start_after_its_target(monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: shown.append(a[1]))
    dialog = GoalDialog()
    dialog._name.setText("Trip")
    dialog._start.setDate(dialog._target.date().addMonths(2))
    dialog._on_accept()
    assert shown == ["Check the Dates"]
    assert dialog.result() != QDialog.DialogCode.Accepted


def test_a_paycheck_needs_a_source(monkeypatch):
    shown = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a, **k: shown.append(a[1]))
    IncomeDialog()._on_accept()
    assert shown == ["Source Required"]


# ── PaymentDialog's "For month" ─────────────────────────────────────────────

def _rent_dialog(paid_on: str) -> PaymentDialog:
    dialog = PaymentDialog()
    dialog._bill_combo.setCurrentIndex(dialog._bill_combo.findText("Rent"))
    dialog._date.setDate(QDate.fromString(paid_on, "yyyy-MM-dd"))
    return dialog


@pytest.fixture
def rent() -> int:
    return bills.add(Bill(name="Rent", amount=Decimal("1200"), due_day=1))


def test_paying_ahead_is_filled_in_as_next_month(rent):
    payments.add(Payment(amount=Decimal("1200"), paid_date="2026-12-01", bill_id=rent))
    payment = _rent_dialog("2026-12-30").payment()
    assert (payment.paid_date, payment.for_month) == ("2026-12-30", "2027-01")


def test_a_month_the_user_picked_is_not_overwritten(rent):
    dialog = _rent_dialog("2026-12-30")
    assert dialog.payment().for_month == "2026-12"
    dialog._for_month.setDate(QDate(2027, 1, 1))
    dialog._date.setDate(QDate(2026, 12, 29))
    assert dialog.payment().for_month == "2027-01"


def test_the_month_arrows_cross_the_end_of_the_year(rent):
    # Qt's own date field greys out the up arrow in December.
    dialog = _rent_dialog("2026-12-30")
    dialog._for_month.setCurrentSection(QDateEdit.Section.MonthSection)
    assert dialog._for_month.stepEnabled() & QDateEdit.StepEnabledFlag.StepUpEnabled
    dialog._for_month.stepUp()
    assert dialog.payment().for_month == "2027-01"
    dialog._for_month.stepDown()
    assert dialog.payment().for_month == "2026-12"


def test_editing_a_payment_keeps_its_month(rent):
    payments.add(Payment(amount=Decimal("1200"), paid_date="2026-12-30", bill_id=rent,
                         for_month="2027-01"))
    assert PaymentDialog(payment=payments.get_all()[0]).payment().for_month == "2027-01"


def test_paid_in_full_follows_the_amount_until_the_user_decides(rent):
    dialog = _rent_dialog("2026-12-30")
    assert dialog.payment().in_full
    dialog._amount.setValue(1100)
    assert not dialog.payment().in_full
    dialog._in_full.click()
    dialog._amount.setValue(1150)
    assert dialog.payment().in_full


def test_the_last_part_payment_is_paid_in_full(rent):
    payments.add(Payment(amount=Decimal("1000"), paid_date="2026-12-01", bill_id=rent))
    dialog = _rent_dialog("2026-12-30")
    dialog._amount.setValue(200)
    assert dialog.payment().in_full


def test_editing_a_payment_keeps_whether_it_was_in_full(rent):
    for amount, in_full in (("1100", True), ("1100", False), ("1200", True)):
        payment_id = payments.add(Payment(amount=Decimal(amount), paid_date="2026-12-30",
                                          bill_id=rent, in_full=in_full))
        rec = next(p for p in payments.get_all() if p["id"] == payment_id)
        assert PaymentDialog(payment=rec).payment().in_full is in_full
        payments.delete(payment_id)


def test_a_payment_with_no_bill_has_no_month_field(rent):
    dialog = PaymentDialog()
    assert not dialog._form.isRowVisible(dialog._for_month)
    payments.add(dialog.payment())
    assert payments.get_all()[0]["for_month"] == date.today().isoformat()[:7]


def test_editing_a_deleted_goals_payment_keeps_it_as_savings():
    payments.add(Payment(amount=Decimal("5"), paid_date="2026-06-01", category="Savings"))
    assert PaymentDialog(payment=payments.get_all()[0]).payment().category == "Savings"
