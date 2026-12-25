# DB Migration — changes to what existing data means

Load this when a change alters how a stored value is read, or adds a one-time data fixup.

- **A change in meaning needs a migration, even with no new column** (2026-12-25 audit). The fix that
  started converting foreign quotes to dollars left prices already saved in pence in
  `stocks.last_price`, which would have shown about 75 times too high. A code review caught it. When a
  change alters a value's unit or currency, or what it is compared against, decide what happens to rows
  the old code wrote: convert, clear or backfill them. See `_clear_unconverted_prices`,
  `_migrate_payment_months` and the `DEFAULT 1` on `payments.in_full`.
- **Use a run-once marker when the data can't show whether the fixup already ran.** `_get_state` /
  `_set_state` store a `db.…` key in the `preferences` table. A guard on current values alone isn't
  enough: the category rename would undo a user who later renamed "Groceries" back to "Food".
- **A test of a marker-guarded fixup must delete the marker.** `temp_db` has already run `init_db()`, so
  create the old-shape rows, run `DELETE FROM preferences WHERE key='db.…'`, then call `init_db()`
  again. See `test_prices_stored_unconverted_for_foreign_listings_are_cleared_once` in
  `tests/test_db.py`.
- **The schema and migrations live in `_apply_schema()`**, which `init_db()` calls and a restore also
  runs on its staged copy. Add new steps there.
