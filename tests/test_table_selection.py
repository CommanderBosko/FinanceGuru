"""The shared selection helpers in views/_table.py.

Qt keeps a selection by row position, so rewriting a table in place used to leave
the highlight on a different record — and "Mark Paid" then paid that one.
"""

from dataclasses import dataclass

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTableWidget, QTableWidgetItem

from financeguru.views._table import repopulating, selected_record, setup_record_table


@dataclass
class _Rec:
    id: int
    name: str


@pytest.fixture
def table(qapp):
    table = QTableWidget(0, 1)
    setup_record_table(table)
    table.setSortingEnabled(True)
    yield table
    table.deleteLater()


def _fill(table, *names_by_id):
    with repopulating(table):
        table.setRowCount(len(names_by_id))
        for row, (rec_id, name) in enumerate(names_by_id):
            item = QTableWidgetItem(name)
            item.setData(Qt.ItemDataRole.UserRole, _Rec(rec_id, name))
            table.setItem(row, 0, item)


def _select(table, name):
    table.selectRow(next(r for r in range(table.rowCount()) if table.item(r, 0).text() == name))


def test_selection_follows_the_record_when_rows_move(table):
    _fill(table, (1, "b"), (2, "c"))
    _select(table, "b")
    _fill(table, (3, "a"), (1, "z"), (2, "c"))
    assert selected_record(table) == _Rec(1, "z")


def test_nothing_is_selected_once_the_record_is_gone(table):
    _fill(table, (1, "a"), (2, "b"))
    _select(table, "a")
    _fill(table, (2, "b"), (3, "c"))
    assert selected_record(table) is None
    assert table.selectedItems() == []


def test_only_one_row_can_be_selected(table):
    _fill(table, (1, "a"), (2, "b"))
    table.selectRow(0)
    table.selectRow(1)
    assert {i.row() for i in table.selectedItems()} == {1}


def test_dict_records_are_matched_by_id_too(table):
    def fill(*recs):
        with repopulating(table):
            table.setRowCount(len(recs))
            for row, rec in enumerate(recs):
                item = QTableWidgetItem(str(rec["id"]))
                item.setData(Qt.ItemDataRole.UserRole, rec)
                table.setItem(row, 0, item)

    fill({"id": 5}, {"id": 7})
    _select(table, "7")
    fill({"id": 7}, {"id": 9})
    assert selected_record(table)["id"] == 7


def test_sorting_stays_enabled_after_a_repopulate(table):
    _fill(table, (1, "a"))
    assert table.isSortingEnabled()
