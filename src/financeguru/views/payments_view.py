from datetime import date

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QHBoxLayout, QHeaderView, QLineEdit, QMessageBox, QPushButton,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from financeguru.repositories import payments as payment_repo
from financeguru.views.context_menu import attach_row_menu
from financeguru.views.payment_dialog import PaymentDialog
from financeguru.views._month_filter import MonthKey, month_entries, month_prefix
from financeguru.views._table import (
    center, money, repopulating, right, selected_record, setup_record_table,
)


class PaymentsView(QWidget):
    # Emitted after any add/edit/delete that could introduce or remove an
    # "interesting month" — MainWindow connects this to _rebuild_month_list()
    # so the global picker updates immediately instead of only on the next
    # tab switch or DB restore.
    data_changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._rows: list[dict] = []
        # The currently filtered (year, month), or None for "All". Owned
        # locally so this view still works standalone (tests, qt-smoke); under
        # MainWindow it's driven by the global month selector via
        # select_month()/select_all() below.
        self._current_key: MonthKey = (date.today().year, date.today().month)

        layout = QVBoxLayout(self)

        btn_bar = QHBoxLayout()
        self._btn_add = QPushButton("Add Payment")
        self._btn_edit = QPushButton("Edit")
        self._btn_delete = QPushButton("Delete")
        for btn in (self._btn_edit, self._btn_delete):
            btn.setEnabled(False)
        btn_bar.addWidget(self._btn_add)
        btn_bar.addWidget(self._btn_edit)
        btn_bar.addWidget(self._btn_delete)
        btn_bar.addStretch()
        self._search = QLineEdit()
        self._search.setPlaceholderText("Search bills, amounts, dates, notes…")
        self._search.setClearButtonEnabled(True)
        btn_bar.addWidget(self._search)
        layout.addLayout(btn_bar)

        self._table = QTableWidget(0, 5)
        self._table.setHorizontalHeaderLabels(["Bill", "Amount", "Date", "For", "Notes"])
        self._table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self._table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        setup_record_table(self._table)
        self._table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        self._table.setAlternatingRowColors(True)
        self._table.horizontalHeader().setSortIndicator(-1, Qt.SortOrder.AscendingOrder)
        self._table.setSortingEnabled(True)
        layout.addWidget(self._table)

        self._btn_add.clicked.connect(self._on_add)
        self._btn_edit.clicked.connect(self._on_edit)
        self._btn_delete.clicked.connect(self._on_delete)
        self._search.textChanged.connect(self._refresh)
        self._table.itemSelectionChanged.connect(self._on_selection_changed)
        self._table.doubleClicked.connect(self._on_edit)

        attach_row_menu(self._table, [
            ("Add Payment", self._on_add, False),
            None,
            ("Edit", self._on_edit, True),
            ("Delete", self._on_delete, True),
        ])

        self._refresh()

    def refresh(self) -> None:
        # Public hook MainWindow calls after a DB restore / on tab switch (e.g.
        # when a bill is renamed in another tab).
        self._refresh()

    def month_keys(self) -> list[tuple[int, int]]:
        """(year, month) keys this tab currently considers interesting —
        every month from the earliest payment on record through today.

        Used by MainWindow to build the global month selector's entries.
        """
        rows = payment_repo.get_all()  # sorted DESC, so the last row is earliest
        earliest = rows[-1]["paid_date"] if rows else None
        return [key for _, key in month_entries(earliest, include_all=False)]

    def select_month(self, year: int, month: int) -> None:
        """Programmatically select `(year, month)` as the current filter."""
        self._current_key = (year, month)
        self._refresh()

    def select_all(self) -> None:
        """Programmatically select "All" as the current filter."""
        self._current_key = None
        self._refresh()

    def _refresh(self) -> None:
        rows = payment_repo.get_all()  # sorted DESC, so the last row is earliest
        key = self._current_key
        if key is not None:
            prefix = month_prefix(key)
            rows = [r for r in rows if (r["paid_date"] or "").startswith(prefix)]
        query = self._search.text().strip().lower()
        if query:
            rows = [r for r in rows if query in self._haystack(r)]
        self._rows = rows
        with repopulating(self._table):
            self._table.setRowCount(len(self._rows))
            for row, rec in enumerate(self._rows):
                bill_item = QTableWidgetItem(rec["bill_name"] or "Manual")
                bill_item.setData(Qt.ItemDataRole.UserRole, rec)
                self._table.setItem(row, 0, bill_item)
                self._table.setItem(row, 1, right(money(rec["amount"]), float(rec["amount"])))
                self._table.setItem(row, 2, center(rec["paid_date"]))
                self._table.setItem(row, 3, center(self._covers(rec), rec["for_month"]))
                self._table.setItem(row, 4, QTableWidgetItem(rec["notes"] or ""))

    @staticmethod
    def _covers(rec: dict) -> str:
        """The month's bill a payment covers, e.g. "Jan 2027" ("" with no bill)."""
        if rec["bill_id"] is None:
            return ""
        year, month = rec["for_month"].split("-")
        return date(int(year), int(month), 1).strftime("%b %Y")

    @classmethod
    def _haystack(cls, rec: dict) -> str:
        """Lowercased, searchable text spanning a payment's display fields."""
        return " ".join((
            rec["bill_name"] or "Manual",
            money(rec['amount']),
            rec["paid_date"] or "",
            cls._covers(rec),
            rec["notes"] or "",
        )).lower()

    def _on_selection_changed(self) -> None:
        enabled = bool(self._table.selectedItems())
        for btn in (self._btn_edit, self._btn_delete):
            btn.setEnabled(enabled)

    def _on_add(self) -> None:
        dialog = PaymentDialog(self)
        if dialog.exec():
            payment_repo.add(dialog.payment())
            self._refresh()
            self.data_changed.emit()

    def _selected_row(self) -> dict | None:
        return selected_record(self._table)

    def _on_edit(self) -> None:
        rec = self._selected_row()
        if rec is None:
            return
        dialog = PaymentDialog(self, rec)
        if dialog.exec():
            payment_repo.update(dialog.payment())
            self._refresh()
            self.data_changed.emit()

    def _on_delete(self) -> None:
        rec = self._selected_row()
        if rec is None:
            return
        answer = QMessageBox.question(
            self,
            "Delete Payment",
            f"Delete this payment of {money(rec['amount'])} on {rec['paid_date']}?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if answer == QMessageBox.StandardButton.Yes:
            payment_repo.delete(rec["id"])
            self._refresh()
            self.data_changed.emit()
