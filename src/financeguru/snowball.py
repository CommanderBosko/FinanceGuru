import math
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext

from financeguru.models.debt import Debt
from financeguru.money import ZERO, CENT, cents, to_decimal

_MAX_MONTHS = 600
_MONTHS_PER_YEAR = Decimal(12)
_PERCENT = Decimal(100)


@dataclass
class DebtResult:
    name: str
    original_balance: Decimal
    apr: Decimal
    minimum_payment: Decimal
    payoff_month: int
    interest_paid: Decimal


@dataclass
class ScheduleMonth:
    month: int
    payments: list[Decimal]   # amount paid this month, aligned with PayoffPlan.debt_order
    total: Decimal


@dataclass
class PayoffPlan:
    strategy: str
    debt_results: list[DebtResult]   # sorted by payoff order
    debt_order: list[str]            # debt names in payment-priority order (schedule columns)
    schedule: list[ScheduleMonth]    # per-month payment breakdown
    total_months: int
    total_interest: Decimal
    capped: bool                     # True if simulation hit the 600-month limit


def calculate(
    debts: list[Debt],
    extra: float | Decimal,
    lump_sums: list[tuple[int, float | Decimal]] | None = None,
) -> tuple[PayoffPlan, PayoffPlan]:
    with localcontext() as ctx:
        ctx.prec = _digits_needed(debts)
        snowball = _simulate("Snowball", sorted(debts, key=lambda d: d.balance), extra, lump_sums)
        avalanche = _simulate("Avalanche", sorted(debts, key=lambda d: -d.interest_rate), extra, lump_sums)
    return snowball, avalanche


def _digits_needed(debts: list[Debt]) -> int:
    """Decimal precision that survives a debt compounding unpaid to the cap.

    Quantizing to cents raises InvalidOperation once a value outgrows the
    context, and at 100% APR fifty years of interest passes the default 28
    digits. The base 40 covers the starting amounts plus sub-cent guard digits.
    """
    top_rate = max((d.interest_rate for d in debts), default=ZERO)
    growth = 1 + max(float(top_rate), 0.0) / 1200
    return 40 + math.ceil(_MAX_MONTHS * math.log10(growth))


def payoff_date(payoff_month: int) -> str:
    today = date.today()
    total = today.month - 1 + payoff_month
    year = today.year + total // 12
    month = total % 12 + 1
    return date(year, month, 1).strftime("%b %Y")


def _simulate(
    strategy: str,
    ordered: list[Debt],
    extra: float | Decimal,
    lump_sums: list[tuple[int, float | Decimal]] | None = None,
) -> PayoffPlan:
    """Pay ``ordered`` off with one fixed monthly budget, highest priority first.

    The budget is every minimum plus the extra payment, and it stays the same
    until the last debt is gone: a paid-off debt's minimum, including the part
    left over in its final month, moves to the next debt. Both strategies
    therefore spend the same money each month, so they are comparable.
    """
    if not ordered:
        return PayoffPlan(strategy=strategy, debt_results=[], debt_order=[],
                          schedule=[], total_months=0, total_interest=ZERO, capped=False)

    # One-time payments collapsed to {month: total injected that month}
    lump_by_month: dict[int, Decimal] = {}
    for m, raw in (lump_sums or []):
        amount = to_decimal(raw)
        if m >= 1 and amount > 0:
            lump_by_month[m] = lump_by_month.get(m, ZERO) + amount

    states = [
        {"debt": d, "balance": d.balance, "interest_paid": ZERO, "payoff_month": None}
        for d in ordered
    ]
    # A debt entered with a zero (sub-cent) balance is already paid off. Mark it
    # up front so its payoff_month is never left unset (None) when the results
    # are sorted below, and leave its minimum out of the budget: the user isn't
    # actually making that payment, so counting it would pay the other debts off
    # faster than reality.
    monthly_budget = max(ZERO, to_decimal(extra))
    for s in states:
        if s["balance"] < CENT:
            s["balance"] = ZERO
            s["payoff_month"] = 0
        else:
            monthly_budget += s["debt"].minimum_payment
    month = 0
    capped = False
    schedule: list[ScheduleMonth] = []

    while month < _MAX_MONTHS:
        month += 1
        paid = [ZERO] * len(states)

        # Accrue monthly interest on each active debt
        for s in states:
            if s["balance"] > 0:
                interest = s["balance"] * (s["debt"].interest_rate / _PERCENT / _MONTHS_PER_YEAR)
                s["balance"] += interest
                s["interest_paid"] += interest

        remaining = monthly_budget + lump_by_month.get(month, ZERO)

        # Pay minimum on each active debt
        for i, s in enumerate(states):
            if s["balance"] > 0:
                pay = min(s["balance"], s["debt"].minimum_payment)
                s["balance"] = max(ZERO, s["balance"] - pay)
                remaining -= pay
                paid[i] += pay

        # Everything left in the budget goes to the highest-priority unpaid
        # debt, then the next, so no money sits idle while a debt remains.
        for i, s in enumerate(states):
            if s["balance"] <= 0 or remaining <= 0:
                continue
            pay = min(s["balance"], remaining)
            s["balance"] = max(ZERO, s["balance"] - pay)
            remaining -= pay
            paid[i] += pay

        for s in states:
            if s["balance"] < CENT and s["payoff_month"] is None:
                s["balance"] = ZERO
                s["payoff_month"] = month

        schedule.append(ScheduleMonth(
            month=month,
            payments=[cents(p) for p in paid],
            total=cents(sum(paid, ZERO)),
        ))

        if all(s["balance"] == 0 for s in states):
            break
    else:
        capped = True
        for s in states:
            if s["payoff_month"] is None:
                s["payoff_month"] = _MAX_MONTHS

    results = sorted(
        [
            DebtResult(
                name=s["debt"].name,
                original_balance=s["debt"].balance,
                apr=s["debt"].interest_rate,
                minimum_payment=s["debt"].minimum_payment,
                payoff_month=s["payoff_month"],
                interest_paid=cents(s["interest_paid"]),
            )
            for s in states
        ],
        key=lambda r: r.payoff_month,
    )

    return PayoffPlan(
        strategy=strategy,
        debt_results=results,
        debt_order=[d.name for d in ordered],
        schedule=schedule,
        total_months=month,
        total_interest=cents(sum((r.interest_paid for r in results), ZERO)),
        capped=capped,
    )
