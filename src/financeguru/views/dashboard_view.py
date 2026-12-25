import calendar
from datetime import date

from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from PySide6.QtWidgets import (
    QGroupBox, QHBoxLayout, QHeaderView, QLabel,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from financeguru.budget import BillDue, bills_carried_over, bills_due
from financeguru.money import ZERO
from financeguru.repositories import bills as bill_repo
from financeguru.repositories import goals as goal_repo
from financeguru.repositories import payments as payment_repo
from financeguru.views._table import center, money, right

_GREEN = QColor("#2d9e2d")
_RED = QColor("#c0392b")
_ORANGE = QColor("#d35400")


class DashboardView(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        layout = QVBoxLayout(self)

        self._month_label = QLabel()
        font = QFont()
        font.setPointSize(14)
        font.setBold(True)
        self._month_label.setFont(font)
        layout.addWidget(self._month_label)

        bills_group = QGroupBox("Bills This Month")
        bills_layout = QVBoxLayout(bills_group)
        self._bills_table = QTableWidget(0, 4)
        self._bills_table.setHorizontalHeaderLabels(["Name", "Amount", "Due Day", "Status"])
        self._bills_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        # Wide enough for "Overdue (Dec 2026) — $1,200.00 left" on one line.
        self._bills_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.ResizeToContents)
        self._bills_table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._bills_table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        self._bills_table.setAlternatingRowColors(True)
        self._bills_table.verticalHeader().setVisible(False)
        self._bills_table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self._bills_table.setSortingEnabled(True)
        bills_layout.addWidget(self._bills_table)
        layout.addWidget(bills_group)

        summary_group = QGroupBox("Summary")
        summary_layout = QHBoxLayout(summary_group)
        self._lbl_total = QLabel()
        self._lbl_paid = QLabel()
        self._lbl_remaining = QLabel()
        for lbl in (self._lbl_total, self._lbl_paid, self._lbl_remaining):
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            summary_layout.addWidget(lbl)
        layout.addWidget(summary_group)

        self.refresh()

    def refresh(self) -> None:
        today = date.today()
        bills = bill_repo.get_all()
        paid_by_bill = payment_repo.paid_by_bill_and_month()
        due_now = bills_due(bills, goal_repo.get_all(), paid_by_bill, today.year, today.month)
        # Yearly/one-time bills whose most recent due cycle passed unpaid.
        carried = bills_carried_over(bills, paid_by_bill, today.year, today.month)

        self._month_label.setText(today.strftime("%B %Y"))
        self._bills_table.setSortingEnabled(False)
        self._bills_table.setRowCount(len(due_now) + len(carried))

        # A bill's due_day (1-31) may exceed the number of days in the
        # month actually being evaluated (e.g. due_day=31 from a goal
        # mirrored against a 31-day target month, viewed in February).
        # Clamp against *this* month's real last day before comparing to
        # today.day, or the day can never arrive and the bill is silently
        # never flagged due/overdue.
        last_day_this_month = calendar.monthrange(today.year, today.month)[1]

        for row, due in enumerate(due_now):
            effective_due_day = min(due.bill.due_day, last_day_this_month)
            if due.settled:
                status, color = "Paid ✓", _GREEN
            elif effective_due_day < today.day:
                status, color = "Overdue", _RED
            else:
                status = f"Due on {effective_due_day}"
                color = _ORANGE if effective_due_day == today.day else None
            self._set_row(row, due, center(str(effective_due_day), effective_due_day), status, color)

        for offset, (due, (year, month)) in enumerate(carried):
            day = min(due.bill.due_day, calendar.monthrange(year, month)[1])
            when = date(year, month, day)
            label = when.strftime("%b") if year == today.year else when.strftime("%b %Y")
            due_text = f"{when:%b} {day}" if year == today.year else f"{when:%b} {day}, {year}"
            self._set_row(
                len(due_now) + offset, due, center(due_text, day), f"Overdue ({label})", _RED
            )
        self._bills_table.setSortingEnabled(True)

        dues = due_now + [due for due, _ in carried]
        total = sum((due.amount for due in dues), ZERO)
        paid = sum((due.paid or ZERO for due in dues), ZERO)
        remaining = sum((due.remaining for due in dues), ZERO)
        self._lbl_total.setText(f"Total Bills\n{money(total)}")
        self._lbl_paid.setText(f"Paid\n{money(paid)}")
        self._lbl_remaining.setText(f"Remaining\n{money(remaining)}")

    def _set_row(self, row: int, due: BillDue, due_item: QTableWidgetItem, status: str, color) -> None:
        if due.paid and not due.settled:
            status += f" — {money(due.remaining)} left"
        amount_item = right(money(due.amount), float(due.amount))
        status_item = center(status)
        if color:
            for item in (amount_item, due_item, status_item):
                item.setForeground(color)
        self._bills_table.setItem(row, 0, QTableWidgetItem(due.bill.name))
        self._bills_table.setItem(row, 1, amount_item)
        self._bills_table.setItem(row, 2, due_item)
        self._bills_table.setItem(row, 3, status_item)
