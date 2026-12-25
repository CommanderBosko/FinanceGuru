# Whole-tree audit

Use this in place of step 2's two review skills when the whole codebase is asked for. There may be no
diff at all: `/security-review` only reads pending changes, and `/code-review` is built around diffs.
On 2026-12-25 neither was used, and three read-only forks did the review.

## Fan out

List the files first (`git ls-files src/financeguru`) and give every one an owner. Keep the data layer
(`db.py`, `categories.py`, `repositories/`) for yourself. Spawn one `fork` per area in a single message
(a fork, so it can see Known Issues from your context):

- **Finance logic:** `reporting.py`, `budget.py`, `snowball.py`, `money.py`, money models, the dashboard,
  charts, salary, debt and income views. Are the figures right, and do two places agree?
- **Views and state:** `main_window.py`, `_month_filter.py`, `_table.py`, `context_menu.py`, and the bills,
  payments, expenses, goals, notes and category views and dialogs. Wrong row edited or deleted, stale
  data, fields lost on edit.
- **Threads, network, stocks, startup, packaging:** `main.py`, `prices.py`, `rates.py`, `currencies.py`,
  `validators.py`, the stocks, tips and converter views, `flake.nix`, `pyproject.toml`, CI,
  `packaging/`, `share/`. Also run `.claude/skills/secret-scan/scripts/secret-scan.sh`.

## Rules to give every fork

- Read-only: don't edit, create or delete anything in the repo, don't commit, don't spawn agents, don't
  invoke the audit skill. Scratch files go in your own folder in the scratchpad.
- **Never touch the real database** in `~/.local/share/financeguru`. Reproduce against a throwaway one
  (`tests/conftest.py`, `.claude/skills/qt-smoke/assets/preamble.py`) under `nix develop`, with offscreen
  Qt via `.claude/skills/qt-visual-verify/scripts/run-headless.sh`.
- Read every file in your area in full. Don't re-report Known Issues unless it is worse than written.
- Report per finding: severity, `file:line`, the defect, trigger and wrong result, evidence, one-line
  fix. Mark it CONFIRMED (reproduced) or PLAUSIBLE (reasoned). Then list what you checked and found clean.

## Afterwards

Re-check every serious finding yourself before it goes in the report, confirm the tree is untouched,
then walk the risk checklist and continue from step 3.
