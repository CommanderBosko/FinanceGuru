from datetime import date
from decimal import Decimal

from financeguru.models.goal import Goal, months_remaining


# A fixed "today" keeps these tests deterministic regardless of the run date.
TODAY = date(2026, 6, 14)


def test_months_remaining_counts_calendar_months():
    assert months_remaining("2026-12-31", TODAY) == 6
    assert months_remaining("2027-06-30", TODAY) == 12


def test_months_remaining_floors_at_one_for_current_month():
    # Same month as today must yield one contribution, not zero.
    assert months_remaining("2026-06-30", TODAY) == 1


def test_months_remaining_floors_at_one_for_past_dates():
    # A target already in the past still yields a single contribution
    # rather than a negative count (which would break monthly_savings).
    assert months_remaining("2026-01-01", TODAY) == 1


def test_monthly_savings_divides_price_over_months():
    goal = Goal(name="Laptop", price=Decimal("1200.00"), target_date="2026-12-31",
                start_date=TODAY.isoformat())
    # June through December is 7 contributions -> 1200 / 7 = 171.428...
    assert goal.monthly_savings() == Decimal("171.43")


def test_monthly_savings_rounds_up_to_the_cent():
    # 1000 / 9 = 111.111... must round UP so contributions fully fund the price.
    goal = Goal(name="Fund", price=Decimal("1000.00"), target_date="2027-02-28",
                start_date=TODAY.isoformat())
    assert goal.monthly_savings() == Decimal("111.12")


def test_monthly_savings_returns_full_price_when_due_now():
    goal = Goal(name="Urgent", price=Decimal("500.00"), target_date="2026-06-30",
                start_date=TODAY.isoformat())
    assert goal.monthly_savings() == Decimal("500.00")


def test_monthly_savings_is_fixed_over_the_start_to_target_span():
    # The plan is set once at start_date -> target_date; it should not shrink
    # or grow just because "today" (wall-clock) has moved on since then.
    goal = Goal(name="Laptop", price=Decimal("1200.00"), target_date="2026-12-31",
                start_date="2026-01-31")
    # January through December is 12 contributions -> 1200 / 12.
    assert goal.monthly_savings() == Decimal("100.00")
