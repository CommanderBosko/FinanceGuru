import sqlite3
from decimal import Decimal

import pytest

import financeguru.db as db
from financeguru.categories import CATEGORIES, DEFAULT_CATEGORY, SAVINGS_CATEGORY
from financeguru.models.bill import Bill
from financeguru.models.expense import Expense
from financeguru.repositories import bills as bill_repo
from financeguru.repositories import categories as category_repo
from financeguru.repositories import expenses as expense_repo


def test_init_db_seeds_canonical_categories_in_order():
    assert category_repo.names() == CATEGORIES


def _forget_category_history(conn) -> None:
    """Make the DB look like one from before init_db() recorded what it had done."""
    conn.execute("DELETE FROM preferences WHERE key LIKE 'db.%'")


def test_rename_migration_renames_category_and_retags_records():
    # Simulate a pre-rename database: roll the seeded names back to the old ones
    # and tag a bill and an expense with them, the way an existing DB would be.
    with db.get_connection() as conn:
        _forget_category_history(conn)
        conn.execute("UPDATE categories SET name='Food' WHERE name='Groceries'")
        conn.execute("UPDATE categories SET name='Eating out' WHERE name='Restaurants'")
    bid = bill_repo.add(Bill(name="Lunch", amount=Decimal("9"), due_day=1, category="Eating out"))
    expense_repo.add(Expense(amount=Decimal("40"), spent_date="2026-06-01", category="Food"))

    db.init_db()  # re-run: the migration renames and re-tags

    names = category_repo.names()
    assert "Groceries" in names and "Food" not in names
    assert "Restaurants" in names and "Eating out" not in names
    assert next(b for b in bill_repo.get_all() if b.id == bid).category == "Restaurants"
    assert expense_repo.get_all()[0].category == "Groceries"


def test_rename_migration_does_not_clobber_an_existing_new_name():
    # If the user already made a "Groceries" category, the old "Food" is left
    # alone rather than triggering a UNIQUE collision.
    with db.get_connection() as conn:
        _forget_category_history(conn)
        conn.execute("UPDATE categories SET name='Food' WHERE name='Groceries'")
    category_repo.add("Groceries")

    db.init_db()  # must be a no-op for this pair, not raise

    names = category_repo.names()
    assert "Groceries" in names and "Food" in names


def test_savings_and_other_are_protected():
    by_name = {c.name: c for c in category_repo.get_all()}
    assert by_name[SAVINGS_CATEGORY].is_protected
    assert by_name[DEFAULT_CATEGORY].is_protected
    assert not by_name["Groceries"].is_protected


def test_seeding_is_idempotent():
    import financeguru.db as db

    db.init_db()  # run again on the already-seeded temp DB
    assert category_repo.names() == CATEGORIES


def test_new_seeded_category_is_backfilled_into_an_older_db_before_savings():
    # Simulate a database created before "Online Shopping" joined the seed list:
    # its row is absent and Savings/Other sit one position earlier. The backfill
    # takes Savings' position, so the order relies on the name tie-break.
    with db.get_connection() as conn:
        _forget_category_history(conn)
        conn.execute("DELETE FROM categories WHERE name='Online Shopping'")
        conn.execute(
            "UPDATE categories SET position = position - 1"
            " WHERE name IN ('Savings', 'Other')"
        )

    db.init_db()

    assert category_repo.names() == CATEGORIES


def test_seeding_leaves_a_user_made_category_of_the_same_name_alone():
    with db.get_connection() as conn:
        _forget_category_history(conn)
        conn.execute("DELETE FROM categories WHERE name='Online Shopping'")
    category_repo.add("Online Shopping")  # user created it themselves

    db.init_db()

    assert category_repo.names().count("Online Shopping") == 1


def test_add_appends_after_seeded_categories():
    category_repo.add("Childcare")
    assert category_repo.names()[-1] == "Childcare"


def test_add_duplicate_name_raises_integrity_error():
    with pytest.raises(sqlite3.IntegrityError):
        category_repo.add("Groceries")


def test_rename_user_category():
    cid = category_repo.add("Gifts")
    category_repo.rename(cid, "Presents")
    assert "Presents" in category_repo.names()
    assert "Gifts" not in category_repo.names()


def test_rename_user_category_retags_existing_bills_and_expenses():
    # A user rename (via category_dialog.py) must behave like the built-in
    # startup renames (_rename_category): historical bills/expenses should
    # follow the new name, not stay split across old and new forever.
    cid = category_repo.add("Gifts")
    bid = bill_repo.add(Bill(name="Birthday", amount=Decimal("25"), due_day=5, category="Gifts"))
    expense_repo.add(Expense(amount=Decimal("15"), spent_date="2026-06-01", category="Gifts"))

    category_repo.rename(cid, "Presents")

    assert next(b for b in bill_repo.get_all() if b.id == bid).category == "Presents"
    assert expense_repo.get_all()[0].category == "Presents"


def test_rename_to_existing_name_raises_integrity_error():
    category_repo.add("Gifts")
    cid = category_repo.add("Presents")
    with pytest.raises(sqlite3.IntegrityError):
        category_repo.rename(cid, "Gifts")


def test_rename_protected_category_is_a_no_op():
    other = next(c for c in category_repo.get_all() if c.name == DEFAULT_CATEGORY)
    category_repo.rename(other.id, "Misc")
    assert DEFAULT_CATEGORY in category_repo.names()
    assert "Misc" not in category_repo.names()


def test_delete_user_category():
    cid = category_repo.add("Hobbies")
    category_repo.delete(cid)
    assert "Hobbies" not in category_repo.names()


def test_delete_protected_category_is_a_no_op():
    savings = next(c for c in category_repo.get_all() if c.name == SAVINGS_CATEGORY)
    category_repo.delete(savings.id)
    assert SAVINGS_CATEGORY in category_repo.names()


def _id(name: str) -> int:
    return next(c.id for c in category_repo.get_all() if c.name == name)


def test_renaming_groceries_to_food_survives_the_next_launch():
    # "Food" is also the old name in a one-time migration, which used to run on
    # every launch and undo this.
    category_repo.rename(_id("Groceries"), "Food")
    expense_repo.add(Expense(amount=Decimal("5"), spent_date="2026-12-01", category="Food"))

    db.init_db()

    assert "Food" in category_repo.names() and "Groceries" not in category_repo.names()
    assert expense_repo.get_all()[0].category == "Food"


def test_renamed_and_deleted_seeded_categories_do_not_come_back():
    category_repo.rename(_id("Pets"), "Dog")
    category_repo.delete(_id("Online Shopping"))

    db.init_db()

    names = category_repo.names()
    assert "Dog" in names
    assert "Pets" not in names and "Online Shopping" not in names


def test_a_category_added_to_the_seed_list_later_still_reaches_existing_databases(monkeypatch):
    category_repo.delete(_id("Pets"))
    monkeypatch.setattr(db, "CATEGORIES", [*CATEGORIES, "Childcare"])

    db.init_db()

    assert "Childcare" in category_repo.names()
    assert "Pets" not in category_repo.names()
