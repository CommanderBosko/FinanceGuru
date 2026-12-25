from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QDateEdit, QDialog, QDialogButtonBox, QDoubleSpinBox,
    QFormLayout, QLineEdit, QMessageBox, QTextEdit, QVBoxLayout,
)

from financeguru.models.income import Income
from financeguru.money import MAX_AMOUNT, cents


class IncomeDialog(QDialog):
    def __init__(self, parent=None, income: Income | None = None):
        super().__init__(parent)
        self._income_id = income.id if income else None
        self.setWindowTitle("Edit Paycheck" if income else "Add Paycheck")
        self.setMinimumWidth(360)

        form = QFormLayout()

        self._name = QLineEdit(income.name if income else "")
        self._name.setPlaceholderText("e.g. Bosko — Main Job")
        form.addRow("Source", self._name)

        self._amount = QDoubleSpinBox()
        self._amount.setPrefix("$")
        self._amount.setRange(0.0, MAX_AMOUNT)
        self._amount.setDecimals(2)
        self._amount.setValue(float(income.amount) if income else 0.0)
        form.addRow("Amount", self._amount)

        self._pay_date = QDateEdit(
            QDate.fromString(income.pay_date, "yyyy-MM-dd") if income else QDate.currentDate()
        )
        self._pay_date.setCalendarPopup(True)
        self._pay_date.setDisplayFormat("yyyy-MM-dd")
        form.addRow("Date", self._pay_date)

        self._notes = QTextEdit()  # its constructor would parse the text as HTML
        self._notes.setPlainText(income.notes or "" if income else "")
        self._notes.setFixedHeight(64)
        form.addRow("Notes", self._notes)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.accepted.connect(self._on_accept)
        buttons.rejected.connect(self.reject)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(buttons)

    def _on_accept(self) -> None:
        if not self._name.text().strip():
            QMessageBox.information(self, "Source Required", "Say where the paycheck came from.")
            self._name.setFocus()
            return
        self.accept()

    def income(self) -> Income:
        return Income(
            id=self._income_id,
            name=self._name.text().strip(),
            amount=cents(self._amount.value()),
            pay_date=self._pay_date.date().toString("yyyy-MM-dd"),
            notes=self._notes.toPlainText().strip() or None,
        )
