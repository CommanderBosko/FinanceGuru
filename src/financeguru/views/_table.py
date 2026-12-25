"""Shared QTableWidgetItem builders, display formatters and selection handling.

Every table view needs right- and centre-aligned cells; these were previously
re-declared (often inside per-row loops, rebuilding the closure each iteration)
across the view modules. Import these instead.

Selection lives here too (``setup_record_table``, ``repopulating``,
``selected_record``): Qt tracks it by row *position*, so a view that rewrites
its cells in place leaves the highlight on whichever record landed in that row.
"""

from collections.abc import Generator
from contextlib import contextmanager

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QTableWidget, QTableWidgetItem


def money(value) -> str:
    """The one currency display format: ``$1,234.56``.

    Views were each hand-writing the format string, and one (Expenses) drifted
    to a separator-less variant — route every user-visible amount through here
    so the format can't fork again. Accepts Decimal or float.
    """
    return f"${value:,.2f}"

_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
_CENTER = Qt.AlignmentFlag.AlignCenter


class SortableItem(QTableWidgetItem):
    """Sorts by an attached key instead of its display text.

    QTableWidget's native column-sort (setSortingEnabled) compares cells with
    ``<``, which for a plain QTableWidgetItem means comparing display text.
    That's wrong for money ("$9.00" would sort after "$100.00"), zero-padded
    numbers ("10" before "9"), and non-ISO dates. right()/center() build one
    of these instead of a plain item whenever a ``sort_key`` is given.
    """

    def __init__(self, text: str, sort_key):
        super().__init__(text)
        self._sort_key = sort_key

    def __lt__(self, other):
        if isinstance(other, SortableItem):
            return self._sort_key < other._sort_key
        return super().__lt__(other)


def right(text: str, sort_key=None) -> QTableWidgetItem:
    """A right-aligned (vertically centred) cell — for amounts and numbers.

    Pass ``sort_key`` (the underlying number) for columns whose display text
    doesn't sort the same way as its value — e.g. ``right(money(x), x)``.
    """
    item = SortableItem(text, sort_key) if sort_key is not None else QTableWidgetItem(text)
    item.setTextAlignment(_RIGHT)
    return item


def center(text: str, sort_key=None) -> QTableWidgetItem:
    """A centre-aligned cell — for short codes, dates, and counts.

    Pass ``sort_key`` for the same reason as in ``right()``.
    """
    item = SortableItem(text, sort_key) if sort_key is not None else QTableWidgetItem(text)
    item.setTextAlignment(_CENTER)
    return item


# ── Record selection ────────────────────────────────────────────────────────
# Each row stores its record (a model dataclass, or a dict for payments) under
# UserRole on one cell — column 0 unless a view says otherwise.

def setup_record_table(table: QTableWidget) -> None:
    """Whole-row, one-at-a-time selection — every row action takes one record."""
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)


def _record_id(record):
    return record.get("id") if isinstance(record, dict) else getattr(record, "id", None)


def _record_at(table: QTableWidget, row: int, record_col: int):
    item = table.item(row, record_col)
    return item.data(Qt.ItemDataRole.UserRole) if item is not None else None


def selected_record(table: QTableWidget, record_col: int = 0):
    """The highlighted row's record, or None unless exactly one row is highlighted.

    Reads the selection rather than ``currentRow()``: the "current" cell keeps
    pointing at a row after a Ctrl-click has un-highlighted it.
    """
    rows = {item.row() for item in table.selectedItems()}
    return _record_at(table, rows.pop(), record_col) if len(rows) == 1 else None


@contextmanager
def repopulating(table: QTableWidget, record_col: int = 0) -> Generator[None, None, None]:
    """Rewrite a table's rows while keeping the *record* selected, not the row.

    Suspends sorting for the duration (inserting into a live-sorted table
    reshuffles rows mid-loop), then re-highlights the previously selected record
    wherever it ended up. If it is no longer listed, nothing is selected, so an
    action button can never act on a record the user didn't pick.
    """
    keep = _record_id(selected_record(table, record_col))
    sorting = table.isSortingEnabled()
    table.setSortingEnabled(False)
    table.clearSelection()
    table.setCurrentItem(None)
    try:
        yield
    finally:
        table.setSortingEnabled(sorting)
    if keep is None:
        return
    for row in range(table.rowCount()):
        if _record_id(_record_at(table, row, record_col)) == keep:
            table.selectRow(row)
            return
