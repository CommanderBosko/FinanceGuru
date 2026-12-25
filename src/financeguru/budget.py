"""What each bill asks for in a given month, and how much of it has been paid.

The Dashboard, Bills and Income tabs all answer from here, so they can't disagree
about whether a bill is due, settled, or still owed. Pure functions: callers pass
in what they read from the repositories (``payments.paid_by_bill_and_month()``).
"""
from dataclasses import dataclass
from datetime import date
from decimal import Decimal

from financeguru.models.bill import Bill
from financeguru.models.goal import Goal
from financeguru.models.payment import MonthPaid
from financeguru.money import ZERO

# {bill_id: {"YYYY-MM": what was paid toward that month}}
PaidByBill = dict[int, dict[str, MonthPaid]]


def month_key(year: int, month: int) -> str:
    return f"{year:04d}-{month:02d}"


@dataclass
class BillDue:
    """One bill's cycle: what it asks for and what has been paid toward it."""
    bill: Bill
    amount: Decimal
    paid: Decimal | None    # None = no payment recorded (distinct from $0 paid)
    in_full: bool = False   # marked as paid in full, whatever `amount` is now

    @property
    def settled(self) -> bool:
        return self.paid is not None and (self.in_full or self.paid >= self.amount)

    @property
    def remaining(self) -> Decimal:
        return ZERO if self.settled else self.amount - (self.paid or ZERO)


def paid_toward(bill: Bill, year: int, month: int, by_month: dict[str, MonthPaid]) -> MonthPaid | None:
    """What has been paid toward `bill`'s cycle due in the given month.

    A one-time bill has a single cycle, so every payment counts. A yearly bill's
    runs from its due month until the next one, so a late payment still settles it.
    """
    key = month_key(year, month)
    if bill.recurrence == "one-time":
        months = list(by_month.values())
    elif bill.recurrence == "yearly":
        months = [p for m, p in by_month.items() if key <= m < month_key(year + 1, month)]
    else:
        months = [by_month[key]] if key in by_month else []
    if not months:
        return None
    return MonthPaid(sum((p.total for p in months), ZERO), any(p.in_full for p in months))


def bill_due(bill: Bill, goal: Goal | None, paid: PaidByBill, year: int, month: int) -> BillDue:
    """`bill`'s cycle for the given month. `goal` is the goal it saves for, if any.

    A goal's bill only asks for what the goal still needs: nothing before saving
    starts or once it's funded, and no more than the balance in the last month.
    """
    by_month = paid.get(bill.id, {}) if bill.id is not None else {}
    toward = paid_toward(bill, year, month, by_month)
    amount = bill.amount
    if goal is not None:
        start = date.fromisoformat(goal.start_date)
        if (year, month) < (start.year, start.month):
            amount = ZERO
        else:
            other_months = sum((p.total for p in by_month.values()), ZERO)
            if toward is not None:
                other_months -= toward.total
            amount = min(amount, max(goal.price - other_months, ZERO))
    if toward is None:
        return BillDue(bill, amount, None)
    return BillDue(bill, amount, toward.total, toward.in_full)


def bills_due(
    bills: list[Bill], goals: list[Goal], paid: PaidByBill, year: int, month: int
) -> list[BillDue]:
    """Every active bill asking for money in the given month."""
    goal_by_bill = {g.bill_id: g for g in goals if g.bill_id is not None}
    result = []
    for bill in bills:
        if not bill.is_active or not bill.is_due_in(year, month):
            continue
        goal = goal_by_bill.get(bill.id)
        due = bill_due(bill, goal, paid, year, month)
        if goal is not None and due.amount <= 0 and due.paid is None:
            continue
        result.append(due)
    return result


def bills_carried_over(
    bills: list[Bill], paid: PaidByBill, year: int, month: int
) -> list[tuple[BillDue, tuple[int, int]]]:
    """Unsettled yearly/one-time cycles from before the given month, each with
    the (year, month) it was due. See Bill.overdue_carryover_start for the rules.
    """
    result = []
    for bill in bills:
        start = bill.overdue_carryover_start(year, month) if bill.is_active else None
        if start is None:
            continue
        cycle = (int(start[:4]), int(start[5:7]))
        due = bill_due(bill, None, paid, *cycle)
        if not due.settled:
            result.append((due, cycle))
    return result


def cycle_for(bill: Bill, day: date, by_month: dict[str, MonthPaid]) -> tuple[int, int]:
    """The (year, month) cycle of `bill` a payment on `day` belongs to.

    A yearly bill the Dashboard still lists as overdue comes first, however long
    ago it was due: paying it must clear that row, not pay next year's. Otherwise
    it's whichever due month is closest.
    """
    if bill.recurrence == "one-time" and bill.due_year is not None and bill.due_month is not None:
        return (bill.due_year, bill.due_month)
    if bill.recurrence == "yearly" and bill.due_month is not None:
        if bill.overdue_carryover_start(day.year, day.month) is not None:
            this_year = (day.year, bill.due_month)
            if not _is_settled(bill, this_year, by_month):
                return this_year

        def distance(year: int) -> int:
            return abs((year - day.year) * 12 + bill.due_month - day.month)
        # Later year first, so an exact half-year tie counts as paying early.
        return (min((day.year + 1, day.year, day.year - 1), key=distance), bill.due_month)
    return (day.year, day.month)


def _is_settled(bill: Bill, cycle: tuple[int, int], by_month: dict[str, MonthPaid]) -> bool:
    return bill_due(bill, None, {bill.id: by_month} if bill.id is not None else {}, *cycle).settled


def suggested_cycle(bill: Bill, day: date, by_month: dict[str, MonthPaid]) -> tuple[int, int]:
    """The cycle a payment made on `day` most likely covers.

    Same as ``cycle_for``, except that a monthly bill already settled for this
    month is being paid ahead: December 30's rent payment, with December's already
    in, is January's.
    """
    year, month = cycle_for(bill, day, by_month)
    if bill.recurrence == "monthly" and _is_settled(bill, (year, month), by_month):
        return (year + 1, 1) if month == 12 else (year, month + 1)
    return (year, month)


def monthly_bill(bill: Bill) -> Decimal:
    """Active bill cost expressed as a per-month figure.

    Yearly bills are spread across 12 months; one-time bills are not a
    recurring monthly obligation and are excluded.
    """
    if not bill.is_active:
        return ZERO
    if bill.recurrence == "yearly":
        return bill.amount / 12
    if bill.recurrence == "one-time":
        return ZERO
    return bill.amount  # monthly


def month_obligation(
    bills: list[Bill], goals: list[Goal], paid: PaidByBill, year: int, month: int
) -> Decimal:
    """What bills take out of one specific month's income.

    Yearly bills are spread (see ``monthly_bill``); one-time bills count in full
    in the month they're due; goal bills only while the goal needs them. One
    that's already paid counts as what was really paid, so the figure doesn't
    change when the month becomes a past one.
    """
    spread = sum((monthly_bill(b) for b in bills if b.recurrence == "yearly"), ZERO)
    due = bills_due(bills, goals, paid, year, month)
    return spread + sum(
        (d.paid if d.settled else d.amount for d in due if d.bill.recurrence != "yearly"), ZERO
    )
