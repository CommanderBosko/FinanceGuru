from dataclasses import dataclass
from decimal import Decimal
from typing import NamedTuple


@dataclass
class Payment:
    amount: Decimal
    paid_date: str
    bill_id: int | None = None
    notes: str | None = None
    # "YYYY-MM" — the month's bill this covers, not necessarily the month it was
    # paid in. None means "the month it was paid in".
    for_month: str | None = None
    # Only set on contributions kept after their goal was deleted; otherwise a
    # payment takes its bill's category.
    category: str | None = None
    # Whether nothing more is owed for that month, whatever the bill's listed
    # amount says: the electricity came to less than usual, or the bill's amount
    # was raised after this was paid.
    in_full: bool = False
    id: int | None = None


class MonthPaid(NamedTuple):
    """What has been paid toward one month of a bill."""
    total: Decimal
    in_full: bool = False   # one of the payments was marked as paying it in full
