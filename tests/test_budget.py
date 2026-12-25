from datetime import date
from decimal import Decimal

import pytest

from financeguru.budget import (
    bill_due, bills_carried_over, bills_due, cycle_for, month_obligation, monthly_bill,
    suggested_cycle,
)
from financeguru.models.bill import Bill
from financeguru.models.goal import Goal
from financeguru.models.payment import MonthPaid

D = Decimal


def _rent(**kw) -> Bill:
    return Bill(**{"id": 1, "name": "Rent", "amount": D("1200"), "due_day": 1, **kw})


def _yearly(**kw) -> Bill:
    return _rent(**{"name": "Insurance", "recurrence": "yearly", "due_month": 3, **kw})


def _one_time(**kw) -> Bill:
    return _rent(**{"name": "Roof", "recurrence": "one-time", "due_month": 3, "due_year": 2026, **kw})


def test_monthly_bill_by_recurrence():
    assert monthly_bill(Bill(name="Rent", amount=Decimal("1200"), due_day=1)) == Decimal("1200")
    assert monthly_bill(
        Bill(name="Insurance", amount=Decimal("1200"), due_day=1, recurrence="yearly")
    ) == Decimal("100")
    assert monthly_bill(
        Bill(name="Couch", amount=Decimal("900"), due_day=1, recurrence="one-time")
    ) == Decimal("0")


def test_monthly_bill_inactive_is_zero():
    bill = Bill(name="Gym", amount=Decimal("40"), due_day=1, is_active=False)
    assert monthly_bill(bill) == Decimal("0")


# ── Paid, partly paid, unpaid ───────────────────────────────────────────────

def test_a_partial_payment_leaves_the_rest_owed():
    due = bill_due(_rent(), None, {1: {"2026-07": MonthPaid(D("100"))}}, 2026, 7)
    assert not due.settled
    assert due.remaining == D("1100")


def test_a_payment_counts_for_the_month_it_covers():
    paid = {1: {"2027-01": MonthPaid(D("1200"))}}  # paid December 30, for January
    assert bill_due(_rent(), None, paid, 2027, 1).settled
    assert not bill_due(_rent(), None, paid, 2026, 12).settled


def test_a_zero_amount_bill_is_only_settled_once_a_payment_is_recorded():
    assert not bill_due(_rent(amount=D("0")), None, {}, 2026, 7).settled
    assert bill_due(_rent(amount=D("0")), None, {1: {"2026-07": MonthPaid(D("0"))}}, 2026, 7).settled


def test_a_bill_paid_in_full_stays_paid_when_its_amount_changes():
    paid = {1: {"2026-03": MonthPaid(D("600"), in_full=True)}}
    raised = _yearly(amount=D("650"))
    due = bill_due(raised, None, paid, 2026, 3)
    assert due.settled and due.remaining == 0
    assert bills_carried_over([raised], paid, 2026, 7) == []


@pytest.mark.parametrize("month, settled", [("2025-03", False), ("2026-03", True), ("2026-06", True)])
def test_a_yearly_bill_is_settled_from_its_due_month_until_the_next(month, settled):
    paid = {1: {month: MonthPaid(D("1200"))}}
    assert bill_due(_yearly(), None, paid, 2026, 3).settled is settled
    assert (bills_carried_over([_yearly()], paid, 2026, 7) == []) is settled


def test_a_partly_paid_one_time_bill_carries_over_what_is_left():
    [(due, cycle)] = bills_carried_over([_one_time()], {1: {"2026-02": MonthPaid(D("200"))}}, 2026, 7)
    assert (due.remaining, cycle) == (D("1000"), (2026, 3))


# ── Goal bills ──────────────────────────────────────────────────────────────

def _goal(**kw) -> Goal:
    return Goal(**{"name": "Trip", "price": D("300"), "start_date": "2026-07-01",
                   "target_date": "2026-09-30", "bill_id": 1, **kw})


def _goal_due(paid, year, month) -> list[Decimal]:
    bill = _rent(name="Trip", amount=D("100"), due_day=30)
    return [d.amount for d in bills_due([bill], [_goal()], paid, year, month)]


def test_a_goal_bill_asks_for_nothing_before_it_starts_or_once_funded():
    assert _goal_due({}, 2026, 6) == []
    assert _goal_due({}, 2026, 7) == [D("100")]
    assert _goal_due({1: {"2026-07": MonthPaid(D("300"))}}, 2026, 8) == []


def test_a_goal_bill_stays_listed_as_paid_in_the_month_that_funds_it():
    bill = _rent(name="Trip", amount=D("100"), due_day=30)
    paid = {1: {"2026-07": MonthPaid(D("200")), "2026-08": MonthPaid(D("100"))}}
    [due] = bills_due([bill], [_goal()], paid, 2026, 8)
    assert due.settled


def test_the_last_goal_payment_only_asks_for_the_balance():
    assert _goal_due({1: {"2026-07": MonthPaid(D("240"))}}, 2026, 8) == [D("60")]


# ── Which month a payment is for ────────────────────────────────────────────

def test_paying_again_in_a_settled_month_suggests_the_next_one():
    december = {"2026-12": MonthPaid(D("1200"))}
    assert suggested_cycle(_rent(), date(2026, 12, 30), december) == (2027, 1)
    assert suggested_cycle(_rent(), date(2026, 12, 30), {}) == (2026, 12)


@pytest.mark.parametrize("day, expected", [
    (date(2026, 2, 27), (2026, 3)),   # a few days early
    (date(2026, 12, 20), (2027, 3)),  # early for next year's
    (date(2027, 1, 5), (2027, 3)),
])
def test_a_yearly_payment_goes_to_the_nearest_due_month(day, expected):
    assert cycle_for(_yearly(), day, {"2026-03": MonthPaid(D("1200"))}) == expected


def test_paying_an_overdue_yearly_bill_clears_it_however_late():
    # In December, next March is closer than last March, so the payment used to
    # go to next year and the Dashboard kept showing the bill as overdue.
    december = date(2026, 12, 25)
    assert cycle_for(_yearly(), december, {}) == (2026, 3)
    assert cycle_for(_yearly(), december, {"2026-03": MonthPaid(D("200"))}) == (2026, 3)
    assert suggested_cycle(_yearly(), december, {}) == (2026, 3)


def test_a_one_time_bill_has_only_one_cycle():
    assert cycle_for(_one_time(), date(2027, 8, 1), {}) == (2026, 3)


# ── What bills take out of a month's income ─────────────────────────────────

def test_month_obligation_counts_one_time_bills_only_in_their_month():
    bills = [_rent(), _yearly(id=2), _one_time(id=3, amount=D("2500"))]
    assert month_obligation(bills, [], {}, 2026, 3) == D("1200") + D("100") + D("2500")
    assert month_obligation(bills, [], {}, 2026, 4) == D("1200") + D("100")


def test_a_paid_bill_counts_as_what_was_really_paid():
    paid = {1: {"2026-07": MonthPaid(D("1150"), in_full=True)}}
    assert month_obligation([_rent()], [], paid, 2026, 7) == D("1150")
    assert month_obligation([_rent()], [], {1: {"2026-07": MonthPaid(D("100"))}}, 2026, 7) == D("1200")
