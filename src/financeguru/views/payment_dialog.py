from datetime import date

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QCheckBox, QComboBox, QDateEdit, QDialog, QDialogButtonBox,
    QDoubleSpinBox, QFormLayout, QTextEdit, QVBoxLayout,
)

from financeguru.budget import paid_toward, suggested_cycle
from financeguru.models.bill import Bill
from financeguru.models.payment import Payment
from financeguru.money import MAX_AMOUNT, ZERO, cents
from financeguru.repositories import bills as bill_repo
from financeguru.repositories import payments as payment_repo

_NO_BILL = "— No bill —"


class _MonthEdit(QDateEdit):
    """A month picker whose arrows carry on past the end of the year.

    A plain QDateEdit steps only the field under the cursor and stops at
    December, so January — the usual pick for a bill paid early — would take
    two separate edits.
    """

    def __init__(self, month: QDate, parent=None):
        super().__init__(month, parent)
        self.setDisplayFormat("MMMM yyyy")

    def stepBy(self, steps: int) -> None:
        if self.currentSection() == QDateEdit.Section.MonthSection:
            self.setDate(self.date().addMonths(steps))
        else:
            super().stepBy(steps)

    def stepEnabled(self):
        return QDateEdit.StepEnabledFlag.StepUpEnabled | QDateEdit.StepEnabledFlag.StepDownEnabled


class PaymentDialog(QDialog):
    def __init__(self, parent=None, payment: dict | None = None):
        super().__init__(parent)
        self.setWindowTitle("Edit Payment" if payment else "Add Payment")
        self.setMinimumWidth(360)

        self._payment_id: int | None = payment["id"] if payment else None
        self._category: str | None = payment["category"] if payment else None
        self._bills: list[Bill] = bill_repo.get_all()
        # What the other payments already cover.
        self._paid = payment_repo.paid_by_bill_and_month(exclude_id=self._payment_id)
        # Once the user picks the month themselves (or it was stored earlier),
        # changing the date or bill must not overwrite it.
        self._month_chosen = False
        self._in_full_chosen = False  # same, for the "Paid in full" box

        self._form = form = QFormLayout()

        self._bill_combo = QComboBox()
        self._bill_combo.addItem(_NO_BILL, userData=None)
        for bill in self._bills:
            self._bill_combo.addItem(bill.name, userData=bill)
        form.addRow("Bill", self._bill_combo)

        self._amount = QDoubleSpinBox()
        self._amount.setPrefix("$")
        self._amount.setRange(0.0, MAX_AMOUNT)
        self._amount.setDecimals(2)
        form.addRow("Amount", self._amount)

        self._date = QDateEdit(QDate.currentDate())
        self._date.setCalendarPopup(True)
        self._date.setDisplayFormat("yyyy-MM-dd")
        form.addRow("Date paid", self._date)

        self._for_month = _MonthEdit(QDate.currentDate())
        self._for_month.setToolTip(
            "The month's bill this payment covers — e.g. January for rent paid on December 30."
        )
        form.addRow("For month", self._for_month)

        self._in_full = QCheckBox("Paid in full")
        self._in_full.setToolTip(
            "Nothing more is owed for this month. Tick it when a bill came to less than usual."
        )
        form.addRow("", self._in_full)

        self._notes = QTextEdit()
        self._notes.setFixedHeight(64)
        form.addRow("Notes", self._notes)

        self._bill_combo.currentIndexChanged.connect(self._on_bill_changed)
        self._date.dateChanged.connect(self._suggest_month)
        self._for_month.dateChanged.connect(self._on_month_chosen)
        self._amount.valueChanged.connect(self._suggest_in_full)
        self._in_full.clicked.connect(self._on_in_full_chosen)

        if payment:
            self._prefill(payment)
        self._show_month_row()

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    def _prefill(self, payment: dict) -> None:
        bill_id = payment["bill_id"]
        if bill_id is not None:
            for i in range(self._bill_combo.count()):
                bill = self._bill_combo.itemData(i)
                if bill is not None and bill.id == bill_id:
                    self._bill_combo.setCurrentIndex(i)
                    break
        self._amount.setValue(float(payment["amount"]))
        self._date.setDate(QDate.fromString(payment["paid_date"], "yyyy-MM-dd"))
        self._for_month.setDate(QDate.fromString(f"{payment['for_month']}-01", "yyyy-MM-dd"))
        self._month_chosen = bill_id is not None
        self._suggest_in_full()
        if bill_id is not None and payment["in_full"] != self._in_full.isChecked():
            # Stored against what the amount suggests, so it was a decision:
            # correcting the amount must not undo it.
            self._in_full.setChecked(payment["in_full"])
            self._in_full_chosen = True
        self._notes.setPlainText(payment["notes"] or "")

    def _on_bill_changed(self, index: int) -> None:
        bill: Bill | None = self._bill_combo.itemData(index)
        if bill is not None:
            self._amount.setValue(float(bill.amount))
        self._show_month_row()
        self._suggest_month()

    def _show_month_row(self) -> None:
        # Without a bill there's no month's bill to cover.
        linked = self._bill_combo.currentData() is not None
        self._form.setRowVisible(self._for_month, linked)
        self._form.setRowVisible(self._in_full, linked)

    def _suggest_month(self) -> None:
        bill: Bill | None = self._bill_combo.currentData()
        if bill is None or self._month_chosen:
            self._suggest_in_full()
            return
        paid_on = date.fromisoformat(self._date.date().toString("yyyy-MM-dd"))
        year, month = suggested_cycle(bill, paid_on, self._paid.get(bill.id, {}))
        self._for_month.blockSignals(True)  # a suggestion isn't the user choosing
        self._for_month.setDate(QDate(year, month, 1))
        self._for_month.blockSignals(False)
        self._suggest_in_full()

    def _on_month_chosen(self) -> None:
        self._month_chosen = True
        self._suggest_in_full()

    def _suggest_in_full(self) -> None:
        bill: Bill | None = self._bill_combo.currentData()
        if bill is None or self._in_full_chosen:
            return
        month = self._for_month.date()
        others = paid_toward(bill, month.year(), month.month(), self._paid.get(bill.id, {}))
        total = cents(self._amount.value()) + (others.total if others else ZERO)
        self._in_full.setChecked(total >= bill.amount)

    def _on_in_full_chosen(self) -> None:
        self._in_full_chosen = True

    def payment(self) -> Payment:
        bill: Bill | None = self._bill_combo.currentData()
        return Payment(
            id=self._payment_id,
            bill_id=bill.id if bill else None,
            amount=cents(self._amount.value()),
            paid_date=self._date.date().toString("yyyy-MM-dd"),
            for_month=self._for_month.date().toString("yyyy-MM") if bill else None,
            # Linking to a bill hands the category back to that bill.
            category=None if bill else self._category,
            in_full=bill is not None and self._in_full.isChecked(),
            notes=self._notes.toPlainText().strip() or None,
        )
