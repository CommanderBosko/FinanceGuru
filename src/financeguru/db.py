import csv
import os
import re
import shutil
import sqlite3
import tempfile
from contextlib import closing, contextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Generator

import platformdirs

from financeguru.categories import CATEGORIES, PROTECTED_CATEGORIES


_IDENT_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# The tables every FinanceGuru database must have. Used to reject a restore from
# an unrelated SQLite file before it overwrites the live data.
_CORE_TABLES = {
    "bills", "payments", "stocks", "incomes", "debts", "goals", "stock_tips",
    "expenses",
}

# A cell whose first character is one of these is interpreted as a formula by
# Excel / LibreOffice Calc when the CSV is opened. Prefixing with a literal
# apostrophe neutralises the formula while preserving the displayed value.
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value):
    """Defuse spreadsheet formula injection in an exported cell value."""
    if isinstance(value, str) and value and value[0] in _CSV_FORMULA_PREFIXES:
        return "'" + value
    return value

# Money is handled as Decimal in the app but stored in REAL columns; tell sqlite3
# how to bind a Decimal parameter. Cent-quantized values round-trip exactly.
sqlite3.register_adapter(Decimal, float)

DB_DIR = Path(platformdirs.user_data_dir("financeguru", appauthor=False))
DB_PATH = DB_DIR / "finance.db"


@contextmanager
def get_connection() -> Generator[sqlite3.Connection, None, None]:
    """Yield a configured connection inside a transaction, then close it.

    ``with conn`` commits on success / rolls back on error but never *closes* the
    connection; wrapping it here guarantees the handle (and its file descriptor)
    is released deterministically rather than waiting on GC.
    """
    conn = sqlite3.connect(DB_PATH)
    # Financial data is plaintext SQLite — keep it readable only by the owner,
    # since these machines have multiple local users (bosko, natty).
    try:
        os.chmod(DB_PATH, 0o600)
    except OSError:
        pass
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def _ensure_column(conn, table: str, column: str, ddl: str) -> None:
    """Add a column to an existing table if it isn't already present.

    Table/column names and DDL are interpolated directly (SQLite can't bind
    identifiers with ?), so callers MUST pass trusted constants. The identifier
    checks below guard against a future caller accidentally introducing a SQL
    injection sink.
    """
    if not _IDENT_RE.fullmatch(table) or not _IDENT_RE.fullmatch(column):
        raise ValueError(f"unsafe identifier: {table!r}.{column!r}")
    if not ddl.startswith(column + " "):
        raise ValueError(f"ddl must start with the column name: {ddl!r}")
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {ddl}")


# Bookkeeping kept in the `preferences` table: what init_db() has already done to
# this database, for steps that can't be inferred from the schema alone.
_RENAMES_DONE_KEY = "db.category_renames_done"
_SEEDED_CATEGORIES_KEY = "db.seeded_categories"
_FOREIGN_PRICES_CLEARED_KEY = "db.foreign_prices_cleared"


def _get_state(conn, key: str) -> str | None:
    row = conn.execute("SELECT value FROM preferences WHERE key=?", (key,)).fetchone()
    return row["value"] if row is not None else None


def _set_state(conn, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO preferences (key, value) VALUES (?, ?)"
        " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, value),
    )


# One-time renames of seeded categories, applied to existing databases on
# startup. Each (old, new) renames the `categories` row and re-tags any bills
# and expenses still carrying the old name, so the rename is complete rather
# than leaving the old text on historical records.
_CATEGORY_RENAMES = [
    ("Food", "Groceries"),
    ("Eating out", "Restaurants"),
]


def _rename_category(conn, old: str, new: str) -> None:
    """Rename a category and re-tag the records that reference it.

    Guarded so it is a no-op once applied, on a fresh (not-yet-seeded) database,
    or if the user already has a category with the new name — in which case the
    old one is left alone rather than clobbered.
    """
    names = {row["name"] for row in conn.execute("SELECT name FROM categories")}
    if old not in names or new in names:
        return
    conn.execute("UPDATE categories SET name=? WHERE name=?", (new, old))
    conn.execute("UPDATE bills SET category=? WHERE category=?", (new, old))
    conn.execute("UPDATE expenses SET category=? WHERE category=?", (new, old))


def _apply_category_renames(conn) -> None:
    """Run `_CATEGORY_RENAMES` once per database, ever.

    The per-rename guard can't tell a database that predates a rename from one
    whose user has since renamed Groceries back to "Food" — without the marker,
    that choice was undone at the next launch.
    """
    if _get_state(conn, _RENAMES_DONE_KEY) is not None:
        return
    for old, new in _CATEGORY_RENAMES:
        _rename_category(conn, old, new)
    _set_state(conn, _RENAMES_DONE_KEY, "1")


def _seed_categories(conn) -> None:
    """Add each canonical category the first time this database meets it.

    Remembering which names were offered means one the user has renamed or
    deleted stays gone, while a name added to CATEGORIES later still reaches
    existing databases. The protected ones are always re-ensured because the
    reporting layer depends on them. INSERT OR IGNORE keys on the UNIQUE name,
    so a user's own category of the same name is left alone.
    """
    seeded = set((_get_state(conn, _SEEDED_CATEGORIES_KEY) or "").split("\n"))
    for position, name in enumerate(CATEGORIES):
        protected = name in PROTECTED_CATEGORIES
        if name in seeded and not protected:
            continue
        conn.execute(
            "INSERT OR IGNORE INTO categories (name, position, is_protected)"
            " VALUES (?, ?, ?)",
            (name, position, int(protected)),
        )
    offered = sorted((seeded | set(CATEGORIES)) - {""})
    _set_state(conn, _SEEDED_CATEGORIES_KEY, "\n".join(offered))


def _drop_column(conn, table: str, column: str) -> None:
    """Drop a column from an existing table if present (idempotent).

    Mirrors `_ensure_column`'s identifier validation — table/column names are
    interpolated directly since SQLite can't bind identifiers with `?`.
    """
    if not _IDENT_RE.fullmatch(table) or not _IDENT_RE.fullmatch(column):
        raise ValueError(f"unsafe identifier: {table!r}.{column!r}")
    existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column in existing:
        conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")


def _migrate_income_to_pay_date(conn) -> None:
    """Wipe income rows that predate the switch to a per-paycheck `pay_date`.

    Income moved from "one recurring definition per source" (a bare
    day-of-month, itself previously backfilled from an even older
    frequency/pay_days scheme) to "one dated record per paycheck received".
    None of the old shapes carry a real calendar date, so there's nothing
    sensible to migrate forward — existing rows are cleared per explicit
    product decision, and paychecks are re-logged going forward. Guarded on
    `pay_date` already existing, so this is a no-op after the first run or on
    a fresh database that never had the old shape.
    """
    existing = {row["name"] for row in conn.execute("PRAGMA table_info(incomes)")}
    if "pay_date" in existing:
        return
    conn.execute("DELETE FROM incomes")


def _migrate_goal_start_dates(conn) -> None:
    """Backfill start_date for goals created before the column existed.

    Existing goals have no real "when did saving start" date, so the
    migration date becomes the start — monthly_savings then treats it as the
    beginning of the funding plan rather than dividing by zero on an empty
    string. Guarded on start_date='' so it's a no-op once applied.
    """
    conn.execute(
        "UPDATE goals SET start_date = ? WHERE start_date = ''",
        (date.today().isoformat(),),
    )


def _migrate_payment_months(conn) -> None:
    """Backfill which month's bill each payment covers.

    Payments logged before the column existed only carry the date they were
    made, so they're taken to cover that calendar month — exactly how they were
    counted before. Guarded on for_month='' so it's a no-op once applied.
    """
    conn.execute(
        "UPDATE payments SET for_month = substr(paid_date, 1, 7) WHERE for_month = ''"
    )


def _clear_unconverted_prices(conn) -> None:
    """Forget, once, the market prices stored for foreign listings.

    They were saved in the listing's own currency (pence for VOD.L) but shown and
    totalled as dollars. The next refresh stores them converted. A dot marks an
    exchange suffix, except in US share classes such as BRK.B.
    """
    if _get_state(conn, _FOREIGN_PRICES_CLEARED_KEY) is not None:
        return
    foreign = "ticker LIKE '%.%' AND UPPER(ticker) NOT GLOB '*.[ABC]'"
    conn.execute(f"UPDATE stocks SET last_price=NULL, last_price_date=NULL WHERE {foreign}")
    conn.execute(f"UPDATE stock_tips SET analyst_target=NULL WHERE {foreign}")
    _set_state(conn, _FOREIGN_PRICES_CLEARED_KEY, "1")


def init_db() -> None:
    DB_DIR.mkdir(parents=True, exist_ok=True)
    # Restrict the data directory to the owner; this also covers the -wal/-journal
    # sidecar files SQLite creates alongside finance.db.
    try:
        os.chmod(DB_DIR, 0o700)
    except OSError:
        pass
    with get_connection() as conn:
        _apply_schema(conn)


def _apply_schema(conn) -> None:
    """Bring `conn`'s database to the current schema: tables, then migrations,
    then seeding (that order matters — see the db-migration skill).

    Takes a connection rather than using DB_PATH so a restore can upgrade and
    check its staged copy before that copy replaces the live file.
    """
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS bills (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            name        TEXT    NOT NULL,
            amount      REAL    NOT NULL,
            due_day     INTEGER NOT NULL,
            due_month   INTEGER,
            due_year    INTEGER,
            recurrence  TEXT    NOT NULL DEFAULT 'monthly',
            is_active   INTEGER NOT NULL DEFAULT 1,
            notes       TEXT,
            category    TEXT    NOT NULL DEFAULT 'Other'
        );

        -- for_month ("YYYY-MM") is the month's bill a payment covers, which
        -- isn't always the month it was made in (January's rent paid on
        -- December 30). It decides paid/overdue; spending reports keep using
        -- paid_date. category is normally NULL (a payment inherits its bill's);
        -- it's set when a deleted goal's contributions outlive the bill, so they
        -- keep counting as Savings instead of turning into spending. in_full
        -- means nothing more is owed for that month; it defaults to 1 because the
        -- payments that predate it were all treated that way.
        -- (Kept out here because SQLite stores comments written inside the
        -- parentheses, and one before the last column breaks DROP COLUMN.)
        CREATE TABLE IF NOT EXISTS payments (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            bill_id     INTEGER REFERENCES bills(id) ON DELETE CASCADE,
            amount      REAL    NOT NULL,
            paid_date   TEXT    NOT NULL,
            notes       TEXT,
            for_month   TEXT    NOT NULL DEFAULT '',
            category    TEXT,
            in_full     INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS stocks (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            ticker          TEXT    NOT NULL,
            shares          REAL    NOT NULL,
            purchase_price  REAL    NOT NULL,
            purchase_date   TEXT    NOT NULL,
            notes           TEXT
        );

        CREATE TABLE IF NOT EXISTS incomes (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            name        TEXT    NOT NULL,
            amount      REAL    NOT NULL,
            pay_date    TEXT    NOT NULL,
            notes       TEXT
        );

        CREATE TABLE IF NOT EXISTS debts (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            name            TEXT    NOT NULL,
            balance         REAL    NOT NULL,
            interest_rate   REAL    NOT NULL,
            minimum_payment REAL    NOT NULL,
            notes           TEXT
        );

        CREATE TABLE IF NOT EXISTS goals (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            name        TEXT    NOT NULL,
            price       REAL    NOT NULL,
            target_date TEXT    NOT NULL,
            start_date  TEXT    NOT NULL DEFAULT '',
            bill_id     INTEGER REFERENCES bills(id) ON DELETE SET NULL,
            notes       TEXT
        );

        CREATE TABLE IF NOT EXISTS stock_tips (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            ticker          TEXT    NOT NULL,
            action          TEXT    NOT NULL DEFAULT 'Watch',
            target_price    REAL,
            confidence      INTEGER NOT NULL DEFAULT 3,
            notes           TEXT,
            added_date      TEXT    NOT NULL,
            analyst_action  TEXT,
            analyst_target  REAL,
            analyst_count   INTEGER,
            analyst_updated TEXT
        );

        CREATE TABLE IF NOT EXISTS expenses (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            amount      REAL    NOT NULL,
            spent_date  TEXT    NOT NULL,
            category    TEXT    NOT NULL DEFAULT 'Other',
            notes       TEXT
        );

        -- Daily "tracked net worth" history: stock value − debt balances +
        -- cumulative goal contributions (cash/bank isn't tracked anywhere).
        -- One row per calendar day, upserted on launch and after each price
        -- refresh; accrues so the future trend chart has data to plot.
        -- Deliberately NOT in _CORE_TABLES: that set is the identity check
        -- for restores, and adding to it would reject older, perfectly
        -- valid backups (init_db() after restore creates this table).
        CREATE TABLE IF NOT EXISTS snapshots (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            snap_date    TEXT    NOT NULL UNIQUE,
            stock_value  REAL    NOT NULL,
            debt_total   REAL    NOT NULL,
            goal_savings REAL    NOT NULL,
            net_worth    REAL    NOT NULL
        );

        -- User-managed spending categories. Bills/expenses store their
        -- category as free text (not a foreign key), so deleting a category
        -- here only removes it from the pickers; existing rows keep their
        -- value. Seeded from financeguru.categories.CATEGORIES below.
        CREATE TABLE IF NOT EXISTS categories (
            id           INTEGER PRIMARY KEY AUTOINCREMENT,
            name         TEXT    NOT NULL UNIQUE,
            position     INTEGER NOT NULL DEFAULT 0,
            is_protected INTEGER NOT NULL DEFAULT 0
        );

        -- Cached exchange-rate snapshot for the Currency Converter tab, one
        -- row per pivot base currency actually fetched (currently just
        -- currencies.PIVOT_BASE). rates_json holds the whole table fetched
        -- from Frankfurter as {code: rate string}, so converting between any
        -- two offered currencies is a cross-rate division, not a re-fetch.
        -- Deliberately NOT in _CORE_TABLES: see the comment on `snapshots`
        -- above — it's a new table added after existing backups were made,
        -- and requiring it would reject those older, valid backups.
        CREATE TABLE IF NOT EXISTS currency_rates (
            base       TEXT PRIMARY KEY,
            rates_json TEXT NOT NULL,
            fetched_at TEXT NOT NULL
        );

        -- Generic key/value settings store. First user is the Currency
        -- Converter tab (remembering the last-used From/To codes and
        -- amount), but the table itself is not currency-specific — reuse it
        -- for any future "remember this across restarts" need rather than
        -- adding another single-purpose table. Also NOT in _CORE_TABLES,
        -- same reasoning as currency_rates above.
        CREATE TABLE IF NOT EXISTS preferences (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );

        -- Freeform journal entries filed under a calendar month. month_year
        -- is set explicitly from whichever month is selected in the Notes
        -- tab's picker when the note is added (backfilling into a past
        -- month is intentional), never derived from created_at. A note may
        -- optionally link to at most one Bill or Goal (never both, per the
        -- CHECK) so its row can jump to that tab; ON DELETE SET NULL means
        -- deleting the linked Bill/Goal quietly clears the link instead of
        -- leaving it dangling — NotesView's delete-cascade prompt handles
        -- the "delete the notes too" case explicitly before that delete.
        -- Deliberately NOT in _CORE_TABLES: see the comment on `snapshots`
        -- above — it's a new table added after existing backups were made,
        -- and requiring it would reject those older, valid backups.
        CREATE TABLE IF NOT EXISTS notes (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            month_year  TEXT    NOT NULL,
            created_at  TEXT    NOT NULL,
            body        TEXT    NOT NULL,
            bill_id     INTEGER REFERENCES bills(id) ON DELETE SET NULL,
            goal_id     INTEGER REFERENCES goals(id) ON DELETE SET NULL,
            CHECK (bill_id IS NULL OR goal_id IS NULL)
        );
    """)

    # Migrations for databases created before a column existed.
    _ensure_column(conn, "bills", "category", "category TEXT NOT NULL DEFAULT 'Other'")
    _ensure_column(conn, "bills", "due_month", "due_month INTEGER")
    _ensure_column(conn, "bills", "due_year", "due_year INTEGER")
    _ensure_column(conn, "stocks", "last_price", "last_price REAL")
    _ensure_column(conn, "stocks", "last_price_date", "last_price_date TEXT")
    _ensure_column(conn, "goals", "start_date", "start_date TEXT NOT NULL DEFAULT ''")
    _migrate_goal_start_dates(conn)
    _ensure_column(conn, "payments", "for_month", "for_month TEXT NOT NULL DEFAULT ''")
    _ensure_column(conn, "payments", "category", "category TEXT")
    _ensure_column(conn, "payments", "in_full", "in_full INTEGER NOT NULL DEFAULT 1")
    _migrate_payment_months(conn)
    _clear_unconverted_prices(conn)

    # Wipe pre-pay_date income rows (see _migrate_income_to_pay_date), then
    # add the column and drop whatever legacy shape the table was in.
    _migrate_income_to_pay_date(conn)
    _ensure_column(conn, "incomes", "pay_date", "pay_date TEXT NOT NULL DEFAULT ''")
    _drop_column(conn, "incomes", "pay_day")
    _drop_column(conn, "incomes", "frequency")
    _drop_column(conn, "incomes", "pay_days")

    # Apply category renames before seeding so the new name is already
    # present and seeding doesn't add it a second time.
    _apply_category_renames(conn)
    _seed_categories(conn)


def _temp_beside(target: Path) -> Path:
    """An empty owner-only temp file in ``target``'s directory.

    Same directory so ``os.replace`` onto the target is atomic; mkstemp creates
    it 0600, so financial data is never momentarily world-readable on these
    multi-user machines.
    """
    fd, name = tempfile.mkstemp(prefix=".financeguru-", suffix=".tmp", dir=target.parent)
    os.close(fd)
    return Path(name)


def _require_intact(conn, message: str) -> None:
    """Raise ValueError(message) if SQLite finds the database damaged."""
    try:
        intact = conn.execute("PRAGMA integrity_check(1)").fetchone()[0] == "ok"
    except sqlite3.DatabaseError as exc:
        raise ValueError(message) from exc
    if not intact:
        raise ValueError(message)


def backup_database(dest: Path) -> None:
    """Write a consistent copy of the database to ``dest``.

    Uses SQLite's online backup API so the copy is transactionally consistent
    even if a WAL sidecar holds uncommitted-to-main pages. The copy is written
    to a temp file, checked, and only then moved into place, so a failure (a
    full disk, a damaged source) never leaves a broken or empty backup behind —
    nor replaces a good one.
    """
    dest = Path(dest)
    # Refuse to write through a pre-existing symlink — on these multi-user
    # machines another local user could plant one at a predictable backup
    # filename to redirect the plaintext financial data into a file they own.
    if dest.is_symlink():
        raise ValueError(f"refusing to write backup through a symlink: {dest}")
    temp = _temp_beside(dest)
    try:
        with get_connection() as src, closing(sqlite3.connect(temp)) as dst:
            src.backup(dst)
            _require_intact(dst, "The current database is damaged, so no backup was written.")
        os.replace(temp, dest)
    finally:
        temp.unlink(missing_ok=True)


_AUTO_BACKUP_KEEP = 14
_AUTO_BACKUP_GLOB = "financeguru-auto-*.db"


def auto_backup() -> Path | None:
    """Silent daily rotating backup, run at every launch.

    Called before ``init_db()`` so the copy captures the pre-migration
    database — if a new release ships a bad migration, today's backup still
    holds the untouched data. Skip-if-exists rather than overwrite, so
    relaunching after a restore can't clobber the day's earlier, still-good
    copy. Pruning only ever touches this function's own rotation
    (``financeguru-auto-*.db``); restore's ``.pre-restore-*.bak`` safety
    copies are never candidates. Returns the path written, or None when
    there is no database yet or today's backup already exists.
    """
    if not DB_PATH.exists():
        return None
    backups_dir = DB_DIR / "backups"
    backups_dir.mkdir(parents=True, exist_ok=True)
    try:
        os.chmod(backups_dir, 0o700)
    except OSError:
        pass
    dest = backups_dir / f"financeguru-auto-{datetime.now():%Y%m%d}.db"
    # A 0-byte file is the stub an older version left when its backup failed;
    # it must not stop today's real one.
    if dest.exists() and dest.stat().st_size > 0:
        return None
    backup_database(dest)
    # The date-stamped names sort chronologically, so newest-first is a
    # plain reverse sort; everything past the keep window is dropped.
    rotation = sorted(backups_dir.glob(_AUTO_BACKUP_GLOB), reverse=True)
    for stale in rotation[_AUTO_BACKUP_KEEP:]:
        stale.unlink(missing_ok=True)
    return dest


def _missing_columns(conn) -> list[str]:
    """"table.column" names the current schema has but `conn`'s database lacks."""
    def columns(db, table):
        return {row["name"] for row in db.execute(f'PRAGMA table_info("{table}")')}

    with closing(sqlite3.connect(":memory:")) as reference:
        reference.row_factory = sqlite3.Row
        _apply_schema(reference)
        return sorted(
            f"{table}.{column}"
            for table in _CORE_TABLES
            for column in columns(reference, table) - columns(conn, table)
        )


def _stage_restore(src: Path, staged: Path) -> None:
    """Copy ``src`` to ``staged``, proving it's an intact, usable FinanceGuru
    database and upgrading it to the current schema. Raises ValueError if not.
    """
    damaged = "This backup file is damaged and can't be restored."
    # mode=ro: a plain connect() would create the file if the path is wrong.
    with (
        closing(sqlite3.connect(f"{src.resolve().as_uri()}?mode=ro", uri=True)) as source,
        closing(sqlite3.connect(staged)) as conn,
    ):
        _require_intact(source, damaged)
        names = {
            row[0]
            for row in source.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        missing = _CORE_TABLES - names
        if missing:
            raise ValueError(
                "This file is not a FinanceGuru backup "
                f"(missing tables: {', '.join(sorted(missing))})."
            )
        source.backup(conn)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            with conn:
                _apply_schema(conn)
        except sqlite3.DatabaseError as exc:
            raise ValueError(f"This backup can't be upgraded to the current version ({exc}).") from exc
        missing = _missing_columns(conn)
        if missing:
            raise ValueError(
                "This file is not a FinanceGuru backup "
                f"(missing columns: {', '.join(missing)})."
            )


def restore_database(src: Path) -> Path | None:
    """Replace the live database with the backup at ``src``.

    The backup is copied, checked and migrated in a temp file first and only
    then swapped in, so a damaged or unrelated file is rejected with the live
    data untouched. Keeps a timestamped safety copy of the current data and
    returns its path (None if there was no database yet).
    """
    src = Path(src)
    if not src.is_file():
        raise ValueError(f"No such file: {src}")
    staged = _temp_beside(DB_PATH)
    try:
        _stage_restore(src, staged)

        # A raw file copy, not backup_database(): a damaged live database is a
        # likely reason to be restoring, and must still be preserved as it is.
        safety = None
        if DB_PATH.exists():
            safety = DB_PATH.with_name(
                f"{DB_PATH.stem}.pre-restore-{datetime.now():%Y%m%d-%H%M%S}.bak"
            )
            shutil.copyfile(DB_PATH, safety)
            try:
                os.chmod(safety, 0o600)
            except OSError:
                pass

        # A stale sidecar would be replayed into the restored file.
        for suffix in ("-wal", "-shm", "-journal"):
            DB_PATH.with_name(DB_PATH.name + suffix).unlink(missing_ok=True)
        os.replace(staged, DB_PATH)
    finally:
        staged.unlink(missing_ok=True)
    return safety


def export_all_csv(dest_dir: Path) -> list[Path]:
    """Export every user table to ``dest_dir`` as one CSV file per table.

    Returns the list of files written.
    """
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    with get_connection() as conn:
        tables = [
            row["name"]
            for row in conn.execute(
                "SELECT name FROM sqlite_master "
                "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
                "ORDER BY name"
            )
        ]
        for table in tables:
            # The table name is interpolated into SQL and the filename; only
            # plain identifiers are safe. Names from sqlite_master are normally
            # fine, but a restored/crafted DB could carry one with quotes, "/",
            # or ".." — skip those rather than build an injectable query or write
            # outside the chosen folder.
            if not _IDENT_RE.fullmatch(table):
                continue
            cur = conn.execute(f'SELECT * FROM "{table}"')
            path = dest_dir / f"{table}.csv"
            # The CSV holds the same plaintext financial data as the DB. Create it
            # owner-only *before* writing so it's never momentarily world-readable
            # on these multi-user machines (open(path,"w") would use the umask).
            # O_NOFOLLOW refuses to write through a pre-existing symlink, which
            # another local user could plant at a predictable export filename.
            # It's POSIX-only — Windows has no equivalent flag, so fall back to
            # a no-op there rather than crash with AttributeError.
            fd = os.open(
                path,
                os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0),
                0o600,
            )
            with open(fd, "w", newline="", encoding="utf-8") as f:
                writer = csv.writer(f)
                writer.writerow([_csv_safe(col[0]) for col in cur.description])
                writer.writerows(
                    [_csv_safe(value) for value in row] for row in cur.fetchall()
                )
            # O_CREAT leaves an already-existing file's mode untouched; re-assert.
            try:
                os.chmod(path, 0o600)
            except OSError:
                pass
            written.append(path)
    return written
