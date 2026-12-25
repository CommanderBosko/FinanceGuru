"""Behavioral tests for the Charts tab: the pie's month filter and the bars.

ChartsView's other two charts (the 12-month category bar view and the net
worth trend) are unaffected by the global month selector; their
construction/refresh and the gapped trend are covered by test_views_smoke.py.
Most tests here cover the pie chart's own month state: it can't render "All" as
content, so — like Notes — it has no select_all(), and a globally-selected
"All" is simply never forwarded to it (see MainWindow._broadcast_month). The
last few cover which categories the over-time bars include.
"""

from datetime import date
from decimal import Decimal

import pytest

from financeguru import reporting
from financeguru.models.expense import Expense
from financeguru.repositories import categories as category_repo
from financeguru.repositories import expenses as expense_repo
from financeguru.views.charts_view import ChartsView


@pytest.fixture
def view(qapp, temp_db):
    view = ChartsView()
    yield view
    view.deleteLater()
    qapp.processEvents()


def test_defaults_to_the_current_month(view):
    today = date.today()
    assert view._current_key == (today.year, today.month)


def test_month_keys_match_the_rolling_window(view):
    today = date.today()
    keys = view.month_keys()
    assert len(keys) == 12
    assert (today.year, today.month) in keys


def test_select_month_updates_the_pie_title_and_breakdown(view):
    today = date.today()
    expense_repo.add(Expense(amount=Decimal("50.00"), spent_date=f"{today.year:04d}-{today.month:02d}-05",
                             category="Groceries"))
    view.refresh()

    assert view._current_key == (today.year, today.month)
    assert view._pie_chart.title() == f"Category breakdown — {today.strftime('%B %Y')}"


def test_select_month_with_no_spending_shows_no_spending_title(view):
    # A month within the window but with nothing recorded — an empty pie,
    # not an error.
    today = date.today()
    prior_year, prior_month = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
    view.select_month(prior_year, prior_month)

    label = date(prior_year, prior_month, 1).strftime("%B %Y")
    assert view._pie_chart.title() == f"Category breakdown — {label} (no spending)"


def test_select_month_outside_the_rolling_window_still_renders(view):
    # Accepted per the Project Brief: a globally-selected month outside the
    # pie's own rolling window (e.g. a future one-time bill's due month) is
    # an empty/unaffected state, not a bug — category_breakdown is queried
    # directly and doesn't depend on the window reporting.monthly_spending
    # builds month_keys() from.
    view.select_month(2099, 1)
    assert view._current_key == (2099, 1)
    assert view._pie_chart.title() == "Category breakdown — January 2099 (no spending)"


def test_refresh_keeps_a_still_valid_selection(view):
    today = date.today()
    prior_year, prior_month = (today.year - 1, 12) if today.month == 1 else (today.year, today.month - 1)
    view.select_month(prior_year, prior_month)

    view.refresh()

    assert view._current_key == (prior_year, prior_month)


def test_refresh_never_resets_a_selection_outside_the_window(view):
    # Regression: refresh() must not silently reassign _current_key just
    # because the rolling window moved past it — MainWindow's global picker
    # is the sole source of truth for "which month is selected"; refresh()
    # resetting it on its own would let the toolbar and the pie chart
    # silently diverge (e.g. on a DB restore, or switching back to this tab
    # after a month outside the window was selected).
    view.select_month(2099, 1)
    assert view._current_key == (2099, 1)

    view.refresh()

    assert view._current_key == (2099, 1)


def test_month_keys_is_not_anchored_to_a_stale_self_months(view):
    # Regression: month_keys() must recompute the window fresh each call,
    # not read the cached self._months (which only updates on refresh()) —
    # otherwise a long session that never revisits this tab would keep
    # feeding MainWindow's global list a window anchored to whatever "today"
    # was at the last refresh.
    view._months = [{"year": 1999, "month": 1, "label": "1999-01", "total": 0.0, "by_category": {}}]
    keys = view.month_keys()
    assert keys != [(1999, 1)]
    today = date.today()
    assert (today.year, today.month) in keys


def test_month_keys_does_not_run_the_spending_report(view, monkeypatch):
    # MainWindow calls month_keys() on every tab switch and every edit; it only
    # needs twelve (year, month) pairs, not a year of aggregated spending.
    def _boom(*args, **kwargs):
        raise AssertionError("month_keys() must not aggregate spending")

    monkeypatch.setattr(reporting, "monthly_spending", _boom)
    assert len(view.month_keys()) == 12


# ── Over-time bars ──────────────────────────────────────────────────────────

def _bars(view) -> dict[str, float]:
    """{category: its total across the window}, in stacking order."""
    [series] = view._time_chart.series()
    return {s.label(): sum(s.at(i) for i in range(s.count())) for s in series.barSets()}


def _colors(view) -> dict[str, str]:
    [series] = view._time_chart.series()
    return {s.label(): s.color().name() for s in series.barSets()}


def _spend(category: str, amount: str) -> None:
    expense_repo.add(Expense(amount=Decimal(amount), spent_date=date.today().isoformat(),
                             category=category))


def test_deleting_a_category_keeps_its_past_spending_in_the_bars(view):
    hobby = category_repo.add("Hobby")
    _spend("Hobby", "800")
    _spend("Groceries", "200")
    view.refresh()
    before, colors = _bars(view), _colors(view)
    assert before == {"Groceries": 200.0, "Hobby": 800.0}

    category_repo.delete(hobby)
    view.refresh()

    assert _bars(view) == before
    assert _colors(view) == colors
    # The axis is scaled to the full total, so the bars must add up to it.
    assert sum(_bars(view).values()) == view._time_max()


def test_leftover_categories_come_last_in_a_fixed_order(view):
    # Colours follow stacking order, so it can't depend on which record came first.
    _spend("Zoo", "5")
    _spend("Groceries", "5")
    _spend("Art", "5")
    view.refresh()
    assert list(_bars(view)) == ["Groceries", "Art", "Zoo"]
    [pie] = view._pie_chart.series()
    assert [s.label().split(":")[0] for s in pie.slices()] == ["Groceries", "Art", "Zoo"]
