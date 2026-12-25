from decimal import Decimal

from financeguru.models.bill import Bill
from financeguru.models.payment import MonthPaid, Payment
from financeguru.repositories import bills, payments


def _bill() -> int:
    bill_id = bills.add(Bill(name="Power", amount=Decimal("80.00"), due_day=15))
    assert bill_id
    return bill_id


def test_add_and_get_all_joins_bill_name():
    bill_id = _bill()
    payments.add(Payment(amount=Decimal("80.00"), paid_date="2026-06-01",
                         bill_id=bill_id, notes="paid online"))

    rows = payments.get_all()
    assert len(rows) == 1
    rec = rows[0]
    assert rec["amount"] == Decimal("80.00")
    assert isinstance(rec["amount"], Decimal)
    assert rec["bill_name"] == "Power"
    assert rec["paid_date"] == "2026-06-01"


def test_get_all_orders_by_paid_date_desc():
    bill_id = _bill()
    payments.add(Payment(amount=Decimal("10"), paid_date="2026-01-01", bill_id=bill_id))
    payments.add(Payment(amount=Decimal("20"), paid_date="2026-03-01", bill_id=bill_id))
    payments.add(Payment(amount=Decimal("30"), paid_date="2026-02-01", bill_id=bill_id))
    dates = [r["paid_date"] for r in payments.get_all()]
    assert dates == ["2026-03-01", "2026-02-01", "2026-01-01"]


def test_update_and_delete():
    bill_id = _bill()
    pay_id = payments.add(Payment(amount=Decimal("80.00"), paid_date="2026-06-01",
                                  bill_id=bill_id))
    assert pay_id
    payments.update(Payment(id=pay_id, amount=Decimal("82.50"),
                            paid_date="2026-06-02", bill_id=bill_id, notes="late fee"))
    rec = payments.get_all()[0]
    assert rec["amount"] == Decimal("82.50")
    assert rec["paid_date"] == "2026-06-02"
    assert rec["notes"] == "late fee"

    payments.delete(pay_id)
    assert payments.get_all() == []


def test_deleting_bill_cascades_to_payments():
    bill_id = _bill()
    payments.add(Payment(amount=Decimal("80.00"), paid_date="2026-06-01", bill_id=bill_id))
    bills.delete(bill_id)
    assert payments.get_all() == []


def test_total_paid_by_bill_sums_per_bill():
    a = _bill()
    b = bills.add(Bill(name="Water", amount=Decimal("40.00"), due_day=10))
    payments.add(Payment(amount=Decimal("80.00"), paid_date="2026-06-01", bill_id=a))
    payments.add(Payment(amount=Decimal("80.00"), paid_date="2026-07-01", bill_id=a))
    payments.add(Payment(amount=Decimal("40.00"), paid_date="2026-06-01", bill_id=b))
    # A payment with no bill is excluded from the per-bill totals.
    payments.add(Payment(amount=Decimal("5.00"), paid_date="2026-06-01", bill_id=None))

    totals = payments.total_paid_by_bill()
    assert totals == {a: Decimal("160.00"), b: Decimal("40.00")}


def test_total_paid_by_bill_through_excludes_on_and_after_cutoff():
    a = _bill()
    b = bills.add(Bill(name="Water", amount=Decimal("40.00"), due_day=10))
    payments.add(Payment(amount=Decimal("80.00"), paid_date="2026-05-01", bill_id=a))
    payments.add(Payment(amount=Decimal("80.00"), paid_date="2026-05-31", bill_id=a))
    # On the cutoff date itself — must be excluded ("strictly before").
    payments.add(Payment(amount=Decimal("80.00"), paid_date="2026-06-01", bill_id=a))
    # After the cutoff — also excluded.
    payments.add(Payment(amount=Decimal("80.00"), paid_date="2026-07-01", bill_id=a))
    payments.add(Payment(amount=Decimal("40.00"), paid_date="2026-05-15", bill_id=b))

    totals = payments.total_paid_by_bill_through("2026-06-01")
    assert totals == {a: Decimal("160.00"), b: Decimal("40.00")}


def test_total_paid_by_bill_through_empty_when_all_payments_after_cutoff():
    a = _bill()
    payments.add(Payment(amount=Decimal("80.00"), paid_date="2026-06-01", bill_id=a))
    assert payments.total_paid_by_bill_through("2026-01-01") == {}


def test_totals_have_no_float_residue():
    # Summed by SQL these come to 1979.6399999999999, so a goal costing exactly
    # $1,979.64 was never recognised as fully paid.
    a = _bill()
    for amount in ("997.39", "602.42", "379.83"):
        payments.add(Payment(amount=Decimal(amount), paid_date="2026-05-01", bill_id=a))
    assert payments.total_paid_by_bill() == {a: Decimal("1979.64")}
    assert payments.total_paid_by_bill_through("2026-06-01") == {a: Decimal("1979.64")}


def test_for_month_defaults_to_the_month_paid():
    payments.add(Payment(amount=Decimal("80"), paid_date="2026-12-30", bill_id=_bill()))
    assert payments.get_all()[0]["for_month"] == "2026-12"


def test_paid_by_bill_and_month_groups_by_the_month_covered_not_the_date_paid():
    a = _bill()
    b = bills.add(Bill(name="Water", amount=Decimal("40.00"), due_day=10))
    payments.add(Payment(amount=Decimal("80"), paid_date="2026-12-01", bill_id=a))
    payments.add(Payment(amount=Decimal("50"), paid_date="2026-12-30", bill_id=a, for_month="2027-01"))
    payments.add(Payment(amount=Decimal("30"), paid_date="2027-01-02", bill_id=a, for_month="2027-01"))
    payments.add(Payment(amount=Decimal("40"), paid_date="2026-12-05", bill_id=b))
    payments.add(Payment(amount=Decimal("5"), paid_date="2026-12-31", bill_id=None))

    assert payments.paid_by_bill_and_month() == {
        a: {"2026-12": MonthPaid(Decimal("80")), "2027-01": MonthPaid(Decimal("80"))},
        b: {"2026-12": MonthPaid(Decimal("40"))},
    }


def test_one_payment_in_full_settles_the_month_it_shares():
    a = _bill()
    payments.add(Payment(amount=Decimal("30"), paid_date="2026-12-01", bill_id=a))
    last = payments.add(Payment(amount=Decimal("40"), paid_date="2026-12-20", bill_id=a, in_full=True))
    assert payments.paid_by_bill_and_month() == {a: {"2026-12": MonthPaid(Decimal("70"), True)}}
    assert payments.paid_by_bill_and_month(exclude_id=last) == {a: {"2026-12": MonthPaid(Decimal("30"))}}


def test_a_bill_payment_counts_once_in_the_month_it_covers():
    a = _bill()
    payments.add(Payment(amount=Decimal("80"), paid_date="2026-12-30", bill_id=a, for_month="2027-01"))
    payments.add(Payment(amount=Decimal("70"), paid_date="2026-12-02", bill_id=a, for_month="2026-11"))
    payments.add(Payment(amount=Decimal("5"), paid_date="2026-12-31", bill_id=None))
    assert payments.total_for_month(2026, 11) == Decimal("70")
    assert payments.total_for_month(2026, 12) == Decimal("5")
    assert payments.total_for_month(2027, 1) == Decimal("80")
    assert payments.total_for_month(2027, 1, unlinked_only=True) == Decimal("0")
