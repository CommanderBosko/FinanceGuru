"""Canonical spending categories and the constants that drive categorization.

This list is the *seed* for the user-managed ``categories`` table: on startup
``db.init_db()`` inserts any of these names that are missing (see the seeding
loop there), so a fresh database starts with this set and users grow it from the
Manage Categories dialog. The bill/expense pickers and the charts read the live
list from ``repositories.categories``; the reporting aggregation imports the
special constants below. A name added here is also backfilled into existing
databases at their next launch (a category the user already made with that name
is left alone). Each name is only ever offered once per database, so a seeded
category the user renames or deletes stays that way.
"""

# Order is the seeded display order; user-added categories append after these.
CATEGORIES = [
    "Housing",
    "Utilities",
    "Groceries",
    "Restaurants",
    "Transport",
    "Health",
    "Entertainment",
    "Pets",
    "Online Shopping",
    "Savings",
    "Other",
]

# Assigned to any bill/expense/payment that has no explicit category.
DEFAULT_CATEGORY = "Other"

# Goal contributions are ordinary payments against the goal's linked bill. The
# reporting layer identifies them by goals.bill_id (not by note text) and force-
# categorizes them as Savings. GOAL_NOTE is the note stamped on those payments
# when a goal creates its bill (see goals_view), purely for display/traceability.
SAVINGS_CATEGORY = "Savings"
GOAL_NOTE = "Goal"

# Categories the reporting layer hard-codes (Savings is force-applied to goal
# contributions; Other is the fallback for uncategorized rows). They must always
# exist and keep their exact names, so the management UI cannot rename or delete
# them. Seeded with is_protected=1.
PROTECTED_CATEGORIES = {SAVINGS_CATEGORY, DEFAULT_CATEGORY}
