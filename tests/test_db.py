import csv
import os
import sqlite3
import subprocess
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import pytest

import financeguru.db as db
from financeguru.db import _CORE_TABLES, _csv_safe
from financeguru.models.bill import Bill
from financeguru.models.goal import Goal
from financeguru.models.note import Note
from financeguru.models.payment import Payment
from financeguru.repositories import bills, goals, notes, payments


def _assert_owner_only_mode(path, expected: str) -> None:
    """POSIX-only: Windows chmod/stat semantics don't map to octal owner bits."""
    if sys.platform == "win32":
        return
    assert oct(path.stat().st_mode)[-3:] == expected


def _seed():
    bill_id = bills.add(Bill(name="Power", amount=Decimal("80.00"), due_day=15))
    payments.add(Payment(amount=Decimal("80.00"), paid_date="2026-06-01", bill_id=bill_id))
    return bill_id


# --- _csv_safe -------------------------------------------------------------

@pytest.mark.parametrize("value", ["=1+1", "+1", "-1", "@cmd", "\tx", "\rx"])
def test_csv_safe_prefixes_formula_triggers(value):
    assert _csv_safe(value) == "'" + value


def test_csv_safe_leaves_ordinary_values_untouched():
    assert _csv_safe("Power") == "Power"
    assert _csv_safe("") == ""
    assert _csv_safe(80.0) == 80.0
    assert _csv_safe(None) is None


# --- DB path portability ----------------------------------------------------

@pytest.mark.skipif(sys.platform != "linux", reason="Linux-specific path shape")
def test_default_db_dir_matches_legacy_hardcoded_linux_path(tmp_path):
    """DB_DIR must stay byte-identical to the old hardcoded
    ~/.local/share/financeguru — bosko and natty have real production
    databases at that exact path on gaming and natalie-laptop.
    """
    fake_home = tmp_path / "home" / "testuser"
    fake_home.mkdir(parents=True)
    env = {**os.environ, "HOME": str(fake_home)}
    env.pop("XDG_DATA_HOME", None)

    result = subprocess.run(
        [sys.executable, "-c", "import financeguru.db as db; print(db.DB_DIR)"],
        env=env, capture_output=True, text=True, check=True,
    )
    produced = result.stdout.strip()
    legacy = str(fake_home / ".local" / "share" / "financeguru")
    assert produced == legacy


@pytest.mark.skipif(sys.platform != "win32", reason="Windows-specific path shape")
def test_default_db_dir_matches_windows_localappdata():
    # platformdirs resolves the Windows path via the native SHGetKnownFolderPath
    # API, not by reading %LOCALAPPDATA% out of the process environment — so
    # unlike the Linux/macOS parity tests, overriding the env var in the
    # subprocess has no effect. Assert against the real LOCALAPPDATA instead,
    # which is what the OS API resolves to anyway.
    result = subprocess.run(
        [sys.executable, "-c", "import financeguru.db as db; print(db.DB_DIR)"],
        capture_output=True, text=True, check=True,
    )
    expected = Path(os.environ["LOCALAPPDATA"]) / "financeguru"
    assert result.stdout.strip() == str(expected)


@pytest.mark.skipif(sys.platform != "darwin", reason="macOS-specific path shape")
def test_default_db_dir_matches_macos_application_support(tmp_path):
    fake_home = tmp_path / "home" / "testuser"
    fake_home.mkdir(parents=True)
    env = {**os.environ, "HOME": str(fake_home)}

    result = subprocess.run(
        [sys.executable, "-c", "import financeguru.db as db; print(db.DB_DIR)"],
        env=env, capture_output=True, text=True, check=True,
    )
    assert result.stdout.strip() == str(fake_home / "Library" / "Application Support" / "financeguru")


# --- backup / restore ------------------------------------------------------

def test_backup_creates_a_readable_copy_with_the_data(tmp_path):
    _seed()
    dest = tmp_path / "backup.db"
    db.backup_database(dest)

    assert dest.exists()
    _assert_owner_only_mode(dest, "600")
    con = sqlite3.connect(dest)
    try:
        rows = con.execute("SELECT name FROM bills").fetchall()
    finally:
        con.close()
    assert rows == [("Power",)]


def test_restore_replaces_live_data_and_keeps_a_safety_copy(tmp_path):
    _seed()
    backup = tmp_path / "backup.db"
    db.backup_database(backup)

    # Mutate the live database so we can prove the restore reverted it.
    bills.add(Bill(name="Extra", amount=Decimal("5.00"), due_day=1))
    assert len(bills.get_all()) == 2

    db.restore_database(backup)
    names = [b.name for b in bills.get_all()]
    assert names == ["Power"]

    # A timestamped pre-restore safety copy of the prior DB was written.
    safety = list(db.DB_DIR.glob("finance.pre-restore-*.bak"))
    assert len(safety) == 1


def test_restore_rejects_a_non_financeguru_sqlite_file(tmp_path):
    _seed()
    foreign = tmp_path / "foreign.db"
    con = sqlite3.connect(foreign)
    con.execute("CREATE TABLE unrelated (x INTEGER)")
    con.commit()
    con.close()

    with pytest.raises(ValueError, match="not a FinanceGuru backup"):
        db.restore_database(foreign)

    # The live database is untouched.
    assert [b.name for b in bills.get_all()] == ["Power"]


def test_restore_rejects_a_damaged_backup_and_leaves_live_data_alone(tmp_path):
    _seed()
    backup = tmp_path / "backup.db"
    db.backup_database(backup)
    con = sqlite3.connect(backup)
    page = con.execute("SELECT rootpage FROM sqlite_master WHERE name='bills'").fetchone()[0]
    size = con.execute("PRAGMA page_size").fetchone()[0]
    con.close()
    # Damage one table's page: the header and table list still read fine, which
    # is all restore used to look at.
    data = bytearray(backup.read_bytes())
    data[(page - 1) * size : page * size] = b"\xff" * size
    backup.write_bytes(data)

    with pytest.raises(ValueError, match="damaged"):
        db.restore_database(backup)

    assert [b.name for b in bills.get_all()] == ["Power"]
    assert _leftovers() == []


def test_restore_rejects_a_file_with_the_right_tables_but_wrong_columns(tmp_path):
    _seed()
    fake = tmp_path / "fake.db"
    con = sqlite3.connect(fake)
    for table in _CORE_TABLES:
        con.execute(f"CREATE TABLE {table} (id INTEGER)")
    con.commit()
    con.close()

    with pytest.raises(ValueError):
        db.restore_database(fake)

    assert [b.name for b in bills.get_all()] == ["Power"]
    assert _leftovers() == []


def test_restore_of_a_missing_path_does_not_create_it(tmp_path):
    with pytest.raises(ValueError, match="No such file"):
        db.restore_database(tmp_path / "nope.db")
    assert not (tmp_path / "nope.db").exists()


def test_restore_reports_where_the_safety_copy_is(tmp_path):
    _seed()
    backup = tmp_path / "backup.db"
    db.backup_database(backup)
    bills.add(Bill(name="Extra", amount=Decimal("5.00"), due_day=1))

    safety = db.restore_database(backup)

    con = sqlite3.connect(safety)
    try:
        assert con.execute("SELECT COUNT(*) FROM bills").fetchone() == (2,)
    finally:
        con.close()


def test_restore_can_replace_a_damaged_live_database(tmp_path):
    # The likeliest reason to restore at all.
    _seed()
    backup = tmp_path / "backup.db"
    db.backup_database(backup)
    db.DB_PATH.write_bytes(b"not a database" * 500)

    db.restore_database(backup)

    assert [b.name for b in bills.get_all()] == ["Power"]


def test_restoring_an_older_backup_upgrades_it(tmp_path):
    _seed()
    backup = tmp_path / "backup.db"
    db.backup_database(backup)
    con = sqlite3.connect(backup)
    con.execute("ALTER TABLE payments DROP COLUMN for_month")
    con.execute("ALTER TABLE payments DROP COLUMN category")
    con.execute("ALTER TABLE payments DROP COLUMN in_full")
    con.commit()
    con.close()

    db.restore_database(backup)

    assert payments.get_all()[0]["for_month"] == "2026-06"


def _leftovers() -> list[str]:
    """Temp files a failed backup/restore should have cleaned up."""
    return [p.name for p in db.DB_DIR.rglob(".financeguru-*")]


# --- auto_backup -----------------------------------------------------------

def test_a_failed_auto_backup_leaves_nothing_behind_and_is_retried(monkeypatch):
    _seed()

    def full_disk(*args):
        raise sqlite3.OperationalError("disk I/O error")

    with monkeypatch.context() as m:
        m.setattr(db, "_require_intact", full_disk)  # the last step before the rename
        with pytest.raises(sqlite3.OperationalError):
            db.auto_backup()
    assert list((db.DB_DIR / "backups").iterdir()) == []

    # It used to leave a 0-byte file that made this return None all day.
    assert db.auto_backup() is not None


def test_auto_backup_replaces_an_empty_stub_from_an_older_version():
    _seed()
    backups_dir = db.DB_DIR / "backups"
    backups_dir.mkdir()
    stub = backups_dir / f"financeguru-auto-{datetime.now():%Y%m%d}.db"
    stub.touch()

    assert db.auto_backup() == stub
    assert stub.stat().st_size > 0


def test_a_failed_backup_does_not_destroy_the_previous_one(tmp_path):
    _seed()
    dest = tmp_path / "backup.db"
    db.backup_database(dest)
    good = dest.read_bytes()
    db.DB_PATH.write_bytes(b"not a database" * 500)

    with pytest.raises((ValueError, sqlite3.DatabaseError)):
        db.backup_database(dest)

    assert dest.read_bytes() == good


# --- payments.for_month migration ------------------------------------------

def test_existing_payments_are_assigned_the_month_they_were_paid_in():
    _seed()
    with db.get_connection() as conn:
        # Roll back to the shape before payments recorded a month.
        conn.execute("ALTER TABLE payments DROP COLUMN for_month")
        conn.execute("ALTER TABLE payments DROP COLUMN category")
        conn.execute("ALTER TABLE payments DROP COLUMN in_full")

    db.init_db()

    rec = payments.get_all()[0]
    assert (rec["for_month"], rec["paid_date"], rec["category"]) == ("2026-06", "2026-06-01", None)
    assert rec["in_full"] is True  # how every payment used to be treated


def test_the_payment_month_migration_never_overwrites_a_chosen_month():
    bill_id = _seed()
    payments.add(Payment(amount=Decimal("80"), paid_date="2026-12-30", bill_id=bill_id,
                         for_month="2027-01"))
    db.init_db()
    assert payments.get_all()[0]["for_month"] == "2027-01"


def test_auto_backup_writes_dated_owner_only_copy():
    _seed()
    dest = db.auto_backup()

    assert dest is not None
    assert dest.parent == db.DB_DIR / "backups"
    assert dest.name == f"financeguru-auto-{datetime.now():%Y%m%d}.db"
    _assert_owner_only_mode(dest, "600")
    _assert_owner_only_mode(dest.parent, "700")
    con = sqlite3.connect(dest)
    try:
        assert con.execute("SELECT name FROM bills").fetchall() == [("Power",)]
    finally:
        con.close()


def test_auto_backup_skips_when_today_already_backed_up():
    _seed()
    first = db.auto_backup()
    assert first is not None
    before = first.read_bytes()

    # New data after the backup must NOT be folded in by a second launch —
    # skip-if-exists is what keeps a post-restore relaunch from clobbering
    # the day's earlier, still-good copy.
    bills.add(Bill(name="Extra", amount=Decimal("5.00"), due_day=1))
    assert db.auto_backup() is None
    assert first.read_bytes() == before


def test_auto_backup_returns_none_without_a_database():
    db.DB_PATH.unlink()
    assert db.auto_backup() is None
    assert not (db.DB_DIR / "backups").exists()


def test_auto_backup_prunes_only_its_own_rotation():
    _seed()
    backups_dir = db.DB_DIR / "backups"
    backups_dir.mkdir()
    # 20 older rotation files plus an unrelated pre-restore safety copy.
    for day in range(1, 21):
        (backups_dir / f"financeguru-auto-202605{day:02d}.db").touch()
    keeper = backups_dir / "finance.pre-restore-20260501-120000.bak"
    keeper.touch()

    db.auto_backup()

    rotation = sorted(p.name for p in backups_dir.glob("financeguru-auto-*.db"))
    assert len(rotation) == db._AUTO_BACKUP_KEEP
    assert rotation[-1] == f"financeguru-auto-{datetime.now():%Y%m%d}.db"
    assert rotation[0] == "financeguru-auto-20260508.db"  # 13 newest of May kept
    assert keeper.exists()


# --- export_all_csv --------------------------------------------------------

def test_export_writes_one_csv_per_table_with_headers(tmp_path):
    _seed()
    out = tmp_path / "export"
    written = db.export_all_csv(out)

    names = {p.name for p in written}
    assert {f"{t}.csv" for t in _CORE_TABLES} <= names
    for path in written:
        _assert_owner_only_mode(path, "600")

    bills_csv = out / "bills.csv"
    with open(bills_csv, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    assert rows[0][1] == "name"  # header
    assert any("Power" in row for row in rows[1:])


def test_export_neutralizes_formula_injection(tmp_path):
    bills.add(Bill(name="=HYPERLINK(evil)", amount=Decimal("1.00"), due_day=1))
    out = tmp_path / "export"
    db.export_all_csv(out)

    with open(out / "bills.csv", newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    name_col = rows[0].index("name")
    exported = [r[name_col] for r in rows[1:]]
    assert "'=HYPERLINK(evil)" in exported


# --- _ensure_column --------------------------------------------------------

def test_ensure_column_is_idempotent_and_validates_identifiers():
    with db.get_connection() as conn:
        # Adding an existing column is a no-op (does not raise).
        db._ensure_column(conn, "incomes", "pay_date", "pay_date TEXT NOT NULL DEFAULT ''")
        # Unsafe identifiers are rejected before reaching SQL.
        with pytest.raises(ValueError):
            db._ensure_column(conn, "incomes; DROP TABLE bills", "x", "x TEXT")
        with pytest.raises(ValueError):
            db._ensure_column(conn, "incomes", "pay_date", "DROP TABLE bills")


# --- incomes pay_day -> pay_date migration ----------------------------------

def test_income_migration_wipes_legacy_rows_and_switches_to_pay_date():
    with db.get_connection() as conn:
        # Roll back to the pre-migration shape: recreate `incomes` with the old
        # recurring `pay_day` column (no `pay_date` yet), then insert a row the
        # way the old app would have.
        conn.execute("DROP TABLE incomes")
        conn.execute("""
            CREATE TABLE incomes (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                name        TEXT    NOT NULL,
                amount      REAL    NOT NULL,
                pay_day     INTEGER NOT NULL DEFAULT 1,
                notes       TEXT
            )
        """)
        conn.execute(
            "INSERT INTO incomes (name, amount, pay_day) VALUES (?, ?, ?)",
            ("Natty — Salary", 1500.0, 15),
        )

    db.init_db()  # upgrade

    with db.get_connection() as conn:
        columns = _column_names(conn, "incomes")
        assert "pay_day" not in columns
        assert "pay_date" in columns
        # Old rows carried no real calendar date, so they're cleared rather
        # than guessed at — see _migrate_income_to_pay_date.
        assert conn.execute("SELECT COUNT(*) AS n FROM incomes").fetchone()["n"] == 0

    # A second run is a no-op (idempotent) rather than erroring or re-wiping.
    db.init_db()
    with db.get_connection() as conn:
        assert "pay_date" in _column_names(conn, "incomes")


# --- bills.category schema + migration -------------------------------------

def _column_names(conn, table: str) -> set[str]:
    return {r["name"] for r in conn.execute(f"PRAGMA table_info({table})").fetchall()}


def test_init_db_creates_bills_category_column():
    with db.get_connection() as conn:
        assert "category" in _column_names(conn, "bills")


def test_ensure_column_adds_category_to_a_legacy_bills_table():
    # Drop and recreate a legacy `bills` table lacking the `category` column,
    # writing directly to the fixture's temp DB path.
    con = sqlite3.connect(db.DB_PATH)
    try:
        con.execute("DROP TABLE bills")
        con.execute(
            "CREATE TABLE bills ("
            " id INTEGER PRIMARY KEY,"
            " name TEXT NOT NULL,"
            " amount REAL NOT NULL,"
            " due_day INTEGER NOT NULL,"
            " recurrence TEXT NOT NULL DEFAULT 'monthly',"
            " is_active INTEGER NOT NULL DEFAULT 1,"
            " notes TEXT)"
        )
        con.execute(
            "INSERT INTO bills (name, amount, due_day) VALUES ('Legacy', 12.0, 5)"
        )
        con.commit()
    finally:
        con.close()

    with db.get_connection() as conn:
        assert "category" not in _column_names(conn, "bills")
        db._ensure_column(conn, "bills", "category", "category TEXT NOT NULL DEFAULT 'Other'")
        assert "category" in _column_names(conn, "bills")
        row = conn.execute("SELECT category FROM bills WHERE name='Legacy'").fetchone()
        assert row["category"] == "Other"


# --- expenses core table ---------------------------------------------------

def test_expenses_is_a_core_table():
    assert "expenses" in _CORE_TABLES


# --- notes table -------------------------------------------------------------

def test_notes_table_exists_on_a_fresh_db():
    with db.get_connection() as conn:
        row = conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='notes'"
        ).fetchone()
    assert row is not None


def test_notes_is_not_a_core_table():
    # A brand new table added after existing backups were made — requiring it
    # on restore would reject those older, still-valid backups. Same
    # reasoning as snapshots/currency_rates (see their comments in db.py).
    assert "notes" not in _CORE_TABLES


def test_init_db_is_idempotent_against_an_existing_notes_table():
    note_id = notes.add(Note(body="Keep me", month_year="2026-06"))
    db.init_db()
    remaining = notes.get_for_month(2026, 6)
    assert [n.id for n in remaining] == [note_id]


def test_deleting_linked_bill_clears_notes_link_via_fk():
    bill_id = bills.add(Bill(name="Rent", amount=Decimal("1200.00"), due_day=1))
    note_id = notes.add(Note(body="About rent", month_year="2026-06", bill_id=bill_id))
    bills.delete(bill_id)
    note = notes.get_for_month(2026, 6)[0]
    assert note.id == note_id
    assert note.bill_id is None


def test_deleting_linked_goal_clears_notes_link_via_fk():
    goal_id = goals.add(Goal(name="Car", price=Decimal("500"), target_date="2026-12-31"))
    note_id = notes.add(Note(body="About car", month_year="2026-06", goal_id=goal_id))
    goals.delete(goal_id)
    note = notes.get_for_month(2026, 6)[0]
    assert note.id == note_id
    assert note.goal_id is None


def test_notes_check_constraint_rejects_both_links_at_once():
    bill_id = bills.add(Bill(name="Rent", amount=Decimal("1200.00"), due_day=1))
    goal_id = goals.add(Goal(name="Car", price=Decimal("500"), target_date="2026-12-31"))
    with db.get_connection() as conn, pytest.raises(sqlite3.IntegrityError):
        conn.execute(
            "INSERT INTO notes (month_year, created_at, body, bill_id, goal_id)"
            " VALUES ('2026-06', '2026-06-01T00:00:00', 'both', ?, ?)",
            (bill_id, goal_id),
        )


def test_export_writes_a_csv_for_the_expenses_table(tmp_path):
    _seed()
    out = tmp_path / "export"
    written = db.export_all_csv(out)
    names = {p.name for p in written}
    assert "expenses.csv" in names


def test_prices_stored_unconverted_for_foreign_listings_are_cleared_once():
    from financeguru.models.stock import Stock
    from financeguru.repositories import stocks

    for ticker in ("AAPL", "BRK.B", "VOD.L"):
        stocks.add(Stock(ticker=ticker, shares=Decimal("1"), purchase_price=Decimal("1"),
                         purchase_date="2026-01-02"))

    def prices():
        return {s.ticker: s.last_price for s in stocks.get_all()}

    everything = {t: Decimal("127.05") for t in ("AAPL", "BRK.B", "VOD.L")}
    stocks.set_last_prices(everything, "2026-06-01")
    with db.get_connection() as conn:
        conn.execute("DELETE FROM preferences WHERE key='db.foreign_prices_cleared'")

    db.init_db()
    assert prices() == {**everything, "VOD.L": None}

    # Prices saved from now on are in dollars and must survive a relaunch.
    stocks.set_last_prices(everything, "2026-12-25")
    db.init_db()
    assert prices() == everything
