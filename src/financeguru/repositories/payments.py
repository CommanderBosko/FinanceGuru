from decimal import Decimal

from financeguru.db import get_connection
from financeguru.models.payment import Payment
from financeguru.money import ZERO, to_decimal


def get_all() -> list[dict]:
    with get_connection() as conn:
        rows = conn.execute("""
            SELECT p.id, p.bill_id, p.amount, p.paid_date, p.notes,
                   p.for_month, p.category, b.name AS bill_name
            FROM payments p
            LEFT JOIN bills b ON p.bill_id = b.id
            ORDER BY p.paid_date DESC
        """).fetchall()
    records = []
    for r in rows:
        rec = dict(r)
        rec["amount"] = to_decimal(rec["amount"])
        records.append(rec)
    return records


def _for_month(payment: Payment) -> str:
    return payment.for_month or payment.paid_date[:7]


def add(payment: Payment) -> int:
    with get_connection() as conn:
        cur = conn.execute(
            "INSERT INTO payments (bill_id, amount, paid_date, notes, for_month, category)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (payment.bill_id, payment.amount, payment.paid_date, payment.notes,
             _for_month(payment), payment.category),
        )
        return cur.lastrowid or 0


def update(payment: Payment) -> None:
    with get_connection() as conn:
        conn.execute(
            "UPDATE payments SET bill_id=?, amount=?, paid_date=?, notes=?, for_month=?,"
            " category=? WHERE id=?",
            (payment.bill_id, payment.amount, payment.paid_date, payment.notes,
             _for_month(payment), payment.category, payment.id),
        )


def delete(payment_id: int) -> None:
    with get_connection() as conn:
        conn.execute("DELETE FROM payments WHERE id=?", (payment_id,))


def _sum_by_bill(rows) -> dict[int, Decimal]:
    """Total per bill, added up in Decimal rather than by SQL SUM.

    SUM adds binary floats, and a fully paid goal whose payments came to
    1979.6399999999999 instead of 1979.64 never counted as funded.
    """
    totals: dict[int, Decimal] = {}
    for row in rows:
        totals[row["bill_id"]] = totals.get(row["bill_id"], ZERO) + to_decimal(row["amount"])
    return totals


def total_paid_by_bill() -> dict[int, Decimal]:
    """Sum of all payments made against each bill, keyed by bill_id.

    Used by the Goals tab to subtract paid contributions from a goal's price.
    """
    with get_connection() as conn:
        return _sum_by_bill(conn.execute(
            "SELECT bill_id, amount FROM payments WHERE bill_id IS NOT NULL"
        ))


def total_paid_by_bill_through(cutoff_date: str) -> dict[int, Decimal]:
    """Sum of payments made strictly before `cutoff_date` (an ISO "YYYY-MM-DD"), keyed by bill_id.

    Used by the Goals tab's month filter to compute a goal's remaining balance
    as of the start of a given month, so a goal drops off the list once it was
    already fully funded before that month began.
    """
    with get_connection() as conn:
        return _sum_by_bill(conn.execute(
            "SELECT bill_id, amount FROM payments WHERE bill_id IS NOT NULL AND paid_date < ?",
            (cutoff_date,),
        ))


def paid_by_bill_and_month() -> dict[int, dict[str, Decimal]]:
    """{bill_id: {"YYYY-MM": total}} by the month each payment *covers*.

    What budget.py works from to decide whether a bill's cycle is paid.
    """
    result: dict[int, dict[str, Decimal]] = {}
    with get_connection() as conn:
        for row in conn.execute(
            "SELECT bill_id, for_month, amount FROM payments WHERE bill_id IS NOT NULL"
        ):
            months = result.setdefault(row["bill_id"], {})
            months[row["for_month"]] = (
                months.get(row["for_month"], ZERO) + to_decimal(row["amount"])
            )
    return result


def total_for_month(year: int, month: int, unlinked_only: bool = False) -> Decimal:
    """Everything paid out in a calendar month (by paid_date).

    ``unlinked_only`` restricts it to payments with no bill — money that left the
    account but that no bill's amount accounts for.
    """
    query = "SELECT amount FROM payments WHERE paid_date LIKE ?"
    if unlinked_only:
        query += " AND bill_id IS NULL"
    with get_connection() as conn:
        rows = conn.execute(query, (f"{year:04d}-{month:02d}-%",)).fetchall()
    return sum((to_decimal(row["amount"]) for row in rows), ZERO)
