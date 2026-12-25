import random
import re
from decimal import Decimal

import pytest

from financeguru.models.debt import Debt
from financeguru.snowball import calculate, payoff_date


def _debt(name, balance, rate, minimum) -> Debt:
    return Debt(
        id=0,
        name=name,
        balance=Decimal(balance),
        interest_rate=Decimal(rate),
        minimum_payment=Decimal(minimum),
        notes=None,
    )


def test_calculate_returns_snowball_and_avalanche():
    debts = [_debt("A", "1000", "0", "100")]
    snowball, avalanche = calculate(debts, extra=0)
    assert snowball.strategy == "Snowball"
    assert avalanche.strategy == "Avalanche"


def test_single_zero_interest_debt_pays_off_cleanly():
    snowball, _ = calculate([_debt("A", "1000", "0", "100")], extra=0)
    assert snowball.total_months == 10
    assert snowball.total_interest == Decimal("0.00")
    assert snowball.debt_results[0].payoff_month == 10
    assert not snowball.capped


def test_snowball_orders_by_balance_avalanche_by_rate():
    debts = [
        _debt("Big", "5000", "5", "100"),
        _debt("Small", "1000", "20", "50"),
    ]
    snowball, avalanche = calculate(debts, extra=0)
    # Snowball attacks the smallest balance first.
    assert snowball.debt_order == ["Small", "Big"]
    # Avalanche attacks the highest interest rate first.
    assert avalanche.debt_order == ["Small", "Big"]  # Small also has the higher rate here


def test_avalanche_prioritizes_highest_rate_independent_of_balance():
    debts = [
        _debt("LowRateSmall", "1000", "3", "50"),
        _debt("HighRateBig", "5000", "25", "100"),
    ]
    _, avalanche = calculate(debts, extra=0)
    assert avalanche.debt_order == ["HighRateBig", "LowRateSmall"]


def test_extra_payment_speeds_up_payoff():
    debts = [_debt("A", "1000", "0", "100")]
    base, _ = calculate(debts, extra=0)
    boosted, _ = calculate(debts, extra=100)
    assert boosted.total_months < base.total_months


def test_lump_sum_speeds_up_payoff():
    debts = [_debt("A", "2000", "0", "100")]
    base, _ = calculate(debts, extra=0)
    with_lump, _ = calculate(debts, extra=0, lump_sums=[(2, 1000)])
    assert with_lump.total_months < base.total_months


def test_interest_accrues_on_a_positive_apr_debt():
    snowball, _ = calculate([_debt("Card", "1000", "24", "100")], extra=0)
    assert snowball.total_interest > Decimal("0")


def test_empty_debts_returns_zeroed_plan():
    snowball, avalanche = calculate([], extra=0)
    for plan in (snowball, avalanche):
        assert plan.total_months == 0
        assert plan.debt_results == []
        assert plan.total_interest == Decimal("0")
        assert not plan.capped


def test_payoff_date_formats_as_month_year():
    assert re.fullmatch(r"[A-Z][a-z]{2} \d{4}", payoff_date(3))


def test_debt_that_never_amortizes_is_capped():
    # Minimum payment (1) doesn't cover the monthly interest accrual on a
    # 50% APR balance, so the balance never shrinks and the simulation
    # should hit the 600-month cap instead of looping forever.
    snowball, _ = calculate([_debt("Spiral", "10000", "50", "1")], extra=0)
    assert snowball.capped
    assert snowball.total_months == 600
    assert snowball.debt_results[0].payoff_month == 600


# ── Fixed monthly budget ────────────────────────────────────────────────────
# The unused part of a minimum in the month a debt is paid off used to vanish
# instead of rolling to the next debt. That cost Avalanche more often than
# Snowball, so the app could recommend the more expensive strategy.

def test_leftover_minimum_rolls_to_the_next_debt_in_the_payoff_month():
    debts = [_debt("A", "110", "0", "100"), _debt("B", "1000", "0", "100")]
    snowball, _ = calculate(debts, extra=0)
    # A's last $10 leaves $90 of its minimum: it must go to B, not nowhere.
    assert [m.total for m in snowball.schedule] == [Decimal("200.00")] * 5 + [Decimal("110.00")]
    assert snowball.schedule[1].payments == [Decimal("10.00"), Decimal("190.00")]


def test_a_large_lump_sum_cascades_through_several_debts():
    debts = [_debt("A", "100", "0", "10"), _debt("B", "200", "0", "10"),
             _debt("C", "1000", "0", "10")]
    snowball, _ = calculate(debts, extra=0, lump_sums=[(1, 500)])
    assert snowball.schedule[0].payments == [Decimal("100.00"), Decimal("200.00"), Decimal("230.00")]


def test_zero_balance_debt_contributes_no_minimum_to_the_budget():
    debts = [_debt("Paid", "0", "20", "500"), _debt("Open", "1000", "0", "100")]
    snowball, _ = calculate(debts, extra=0)
    assert snowball.total_months == 10
    assert {r.name: r.payoff_month for r in snowball.debt_results} == {"Paid": 0, "Open": 10}


def _reference_interest(debts, extra, lump_sums, key):
    """Independent float re-implementation: one pot of money per month."""
    owed = [[float(d.balance), float(d.interest_rate) / 1200, float(d.minimum_payment)]
            for d in sorted(debts, key=key)]
    income = sum(o[2] for o in owed) + extra
    interest, months = 0.0, 0
    while any(o[0] >= 0.01 for o in owed) and months < 600:
        months += 1
        pot = income + sum(amount for month, amount in lump_sums if month == months)
        for o in owed:
            accrued = o[0] * o[1] if o[0] >= 0.01 else 0.0
            interest += accrued
            o[0] += accrued
        for limit_to_minimum in (True, False):
            for o in owed:
                pay = min(o[0], pot, o[2] if limit_to_minimum else pot)
                o[0] -= pay
                pot -= pay
    return months, interest


def _random_plans(count):
    rng = random.Random(3)
    for _ in range(count):
        debts = [
            _debt(f"D{i}", rng.randint(100, 9000), rng.randint(0, 30), rng.randint(40, 400))
            for i in range(rng.randint(2, 5))
        ]
        lumps = [(rng.randint(1, 12), rng.randint(100, 3000))] if rng.random() < 0.3 else []
        yield debts, rng.choice([0, 50, 200]), lumps


def test_matches_an_independent_simulation():
    for debts, extra, lumps in _random_plans(150):
        snowball, avalanche = calculate(debts, extra, lumps)
        for plan, key in ((snowball, lambda d: d.balance), (avalanche, lambda d: -d.interest_rate)):
            months, interest = _reference_interest(debts, extra, lumps, key)
            assert plan.total_months == months
            if not plan.capped:
                assert float(plan.total_interest) == pytest.approx(interest, abs=0.05)


def test_the_whole_budget_is_spent_every_month_until_the_last():
    for debts, extra, lumps in _random_plans(150):
        budget = sum(d.minimum_payment for d in debts) + extra
        for plan in calculate(debts, extra, lumps):
            for m in plan.schedule[:-1]:
                due = budget + sum(amount for month, amount in lumps if month == m.month)
                assert m.total == due


def test_snowball_never_beats_avalanche_on_interest():
    for debts, extra, lumps in _random_plans(300):
        snowball, avalanche = calculate(debts, extra, lumps)
        if snowball.capped or avalanche.capped:
            continue
        # Per-debt rounding to the cent can still separate two equal plans.
        assert avalanche.total_interest <= snowball.total_interest + Decimal("0.05")


@pytest.mark.parametrize("rate", ["100", "1000"])
def test_runaway_interest_returns_a_capped_plan_instead_of_raising(rate):
    # Fifty years of compounding outgrows Decimal's default 28 digits, and
    # quantizing such a balance to cents raised InvalidOperation.
    for plan in calculate([_debt("Runaway", "300000", rate, "0")], extra=0):
        assert plan.capped
        assert plan.total_months == 600
        assert plan.total_interest > Decimal("300000")
