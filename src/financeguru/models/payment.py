from dataclasses import dataclass
from decimal import Decimal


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
    id: int | None = None
