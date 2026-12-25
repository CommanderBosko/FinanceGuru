"""Behavioral tests for the Currency Converter tab.

The construction/refresh contract is covered by test_views_smoke (which also
patches RatesFetcher.start to a no-op); these tests drive conversion math,
swap, and preference persistence directly, and feed _on_rates_ready /
_on_fetch_error to simulate fetch outcomes without touching the network --
RatesFetcher's own request/parsing logic is covered in test_rates.py.
"""

from datetime import date
from decimal import Decimal

import pytest

from financeguru.currencies import CURRENCIES, PIVOT_BASE
from financeguru.db import get_connection
from financeguru.rates import RatesFetcher
from financeguru.repositories import currency_rates as rates_repo
from financeguru.repositories import preferences as prefs_repo
from financeguru.views.currency_converter_view import CurrencyConverterView

_RATES = {"USD": Decimal("1"), "EUR": Decimal("0.5"), "GBP": Decimal("0.4")}


@pytest.fixture(autouse=True)
def _no_network(monkeypatch):
    monkeypatch.setattr(RatesFetcher, "start", lambda self: None)


@pytest.fixture
def view(qapp, temp_db):
    v = CurrencyConverterView()
    yield v
    v.deleteLater()
    qapp.processEvents()


def test_defaults_to_usd_eur_with_no_result_before_rates_load(view):
    assert view._from_combo.currentData() == "USD"
    assert view._to_combo.currentData() == "EUR"
    assert view._result.text() == "—"


def test_recomputes_once_rates_arrive(view):
    view._on_rates_ready(_RATES, "2026-08-15")
    assert view._result.text() == "50.00 EUR"
    assert "Rates as of 2026-08-15" in view._status.text()


def test_rates_are_cached_for_next_launch(view):
    view._on_rates_ready(_RATES, "2026-08-15")
    cached = rates_repo.get_cached(PIVOT_BASE)
    assert cached is not None
    assert cached.rates["EUR"] == Decimal("0.5")
    assert cached.fetched_at == "2026-08-15"


def test_fetch_error_with_no_cache_shows_message_and_blanks_result(view):
    view._on_fetch_error("Could not fetch exchange rates. Check your connection and try again.")
    assert view._result.text() == "—"
    assert "connection" in view._status.text()


def test_fetch_error_with_existing_cache_keeps_showing_it(view):
    view._on_rates_ready(_RATES, "2026-08-15")
    view._on_fetch_error("network down")
    assert "Offline" in view._status.text()
    assert view._result.text() == "50.00 EUR"  # unchanged -- still usable offline


def test_swap_exchanges_from_and_to(view):
    view._on_rates_ready(_RATES, "2026-08-15")
    view._to_combo.setCurrentIndex(view._to_combo.findData("GBP"))
    view._on_swap()
    assert view._from_combo.currentData() == "GBP"
    assert view._to_combo.currentData() == "USD"


def test_input_changes_persist_as_preferences(view):
    view._to_combo.setCurrentIndex(view._to_combo.findData("GBP"))
    view._amount.setValue(250.0)
    assert prefs_repo.get("currency_converter.to") == "GBP"
    assert prefs_repo.get("currency_converter.amount") == "250.00"


def test_reopening_the_view_restores_saved_preferences(view, qapp):
    view._to_combo.setCurrentIndex(view._to_combo.findData("GBP"))
    view._amount.setValue(250.0)

    reopened = CurrencyConverterView()
    assert reopened._to_combo.currentData() == "GBP"
    assert reopened._amount.value() == 250.0
    reopened.deleteLater()
    qapp.processEvents()


def test_refresh_never_triggers_a_network_fetch(view, monkeypatch):
    # refresh() is DB-local only (matching Stocks/Stock Tips' convention) --
    # even with a stale/missing cache, it must not itself start a fetch.
    started = []
    monkeypatch.setattr(RatesFetcher, "start", lambda self: started.append(True))
    view.refresh()
    assert started == []


def test_refresh_reloads_preferences(view):
    # Simulates a DB restore swapping in different saved preferences: refresh()
    # must pick them up rather than leave the combos/amount on pre-restore
    # values (the "view goes stale after a DB restore" bug class).
    prefs_repo.set("currency_converter.from", "GBP")
    prefs_repo.set("currency_converter.to", "JPY")
    prefs_repo.set("currency_converter.amount", "42.00")

    view.refresh()

    assert view._from_combo.currentData() == "GBP"
    assert view._to_combo.currentData() == "JPY"
    assert view._amount.value() == 42.00


def test_refresh_button_forces_a_fetch_even_when_cache_is_fresh(view, monkeypatch):
    view._on_rates_ready(_RATES, date.today().isoformat())
    started = []
    monkeypatch.setattr(RatesFetcher, "start", lambda self: started.append(True))
    view._refresh_btn.click()
    assert started == [True]


def test_zero_decimal_currency_shows_no_decimal_places(view):
    # JPY has no minor unit; money.cents()'s 2-decimal convention is wrong for
    # it (see currencies.ZERO_DECIMAL_CURRENCIES).
    rates = dict(_RATES, JPY=Decimal("150"))
    view._on_rates_ready(rates, "2026-08-15")
    view._to_combo.setCurrentIndex(view._to_combo.findData("JPY"))
    assert view._result.text() == "15,000 JPY"
    assert "." not in view._result.text()


def test_stale_saved_currency_falls_back_to_documented_default(view, qapp):
    # A saved code that no longer matches any CURRENCIES entry (list edited,
    # or a corrupted row) must fall back to DEFAULT_FROM/DEFAULT_TO, not
    # whatever sits at combo index 0.
    prefs_repo.set("currency_converter.from", "XXX")

    reopened = CurrencyConverterView()
    assert reopened._from_combo.currentData() == "USD"  # DEFAULT_FROM, not index 0
    reopened.deleteLater()
    qapp.processEvents()


def test_swap_persists_and_recomputes_exactly_once(view, monkeypatch):
    view._on_rates_ready(_RATES, "2026-08-15")
    view._to_combo.setCurrentIndex(view._to_combo.findData("GBP"))

    calls = []
    monkeypatch.setattr(prefs_repo, "set_many", lambda items: calls.append(items))
    view._on_swap()

    assert len(calls) == 1


def test_rates_ready_updates_ui_even_if_the_cache_write_fails(view, monkeypatch):
    def boom(rates):
        raise OSError("disk full")

    monkeypatch.setattr(rates_repo, "save", boom)
    view._on_rates_ready(_RATES, "2026-08-15")

    assert view._result.text() == "50.00 EUR"
    assert "Rates as of 2026-08-15" in view._status.text()


# ── Fetch status survives refresh() ─────────────────────────────────────────
# The launch fetch ends while the Dashboard is showing; opening this tab then
# calls refresh(), which used to overwrite whatever the fetch had reported.

def test_offline_status_survives_refresh(view):
    view._on_rates_ready(_RATES, "2026-08-15")
    view._on_fetch_error("network down")
    view.refresh()
    assert "Offline" in view._status.text()
    assert "2026-08-15" in view._status.text()


def test_error_with_no_cache_survives_refresh(view):
    view._on_fetch_error("Could not fetch exchange rates.")
    view.refresh()
    assert view._status.text() == "Could not fetch exchange rates."


def test_a_successful_fetch_clears_the_offline_status(view):
    view._on_fetch_error("network down")
    view._on_rates_ready(_RATES, "2026-08-16")
    view.refresh()
    assert view._status.text() == "Rates as of 2026-08-16"


def test_fetching_status_survives_refresh_while_a_fetch_is_running(view):
    # _no_network stubs start(), so the constructor's fetch never completes.
    view._load_cached_rates()
    view.refresh()
    assert "Fetching" in view._status.text()


# ── Rate display ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("rate, shown", [
    ("16300.5", "1 USD = 16300.5000 EUR"),
    ("0.5", "1 USD = 0.5000 EUR"),
    ("0.0613", "1 USD = 0.06130 EUR"),
    ("0.0000454321", "1 USD = 0.00004543 EUR"),
])
def test_small_rates_keep_significant_digits(view, rate, shown):
    view._on_rates_ready({"USD": Decimal("1"), "EUR": Decimal(rate)}, "2026-08-15")
    assert view._rate_label.text() == shown


def test_a_currency_missing_from_the_table_is_explained(view):
    view._on_rates_ready(_RATES, "2026-08-15")
    view._to_combo.setCurrentIndex(view._to_combo.findData("JPY"))
    assert view._result.text() == "—"
    assert view._rate_label.text() == "No rate published for JPY"


def test_lev_is_no_longer_offered():
    assert "BGN" not in {code for code, _ in CURRENCIES}


def test_a_saved_lev_preference_and_cache_still_load(view, qapp):
    prefs_repo.set("currency_converter.to", "BGN")
    view._on_rates_ready(dict(_RATES, BGN=Decimal("1.8")), "2026-08-15")

    reopened = CurrencyConverterView()
    assert reopened._to_combo.currentData() == "EUR"  # DEFAULT_TO
    assert reopened._result.text() == "50.00 EUR"
    reopened.deleteLater()
    qapp.processEvents()


# ── A bad cache must never stop the app ─────────────────────────────────────
# MainWindow builds this view, so an exception here means no window at all.

@pytest.mark.parametrize("rates_json", [
    '{"USD": "0", "EUR": "0.5"}',
    '{"USD": "NaN", "EUR": "0.5"}',
    '{"USD": "1", "EUR": "1e40"}',
    "not json",
])
def test_view_opens_on_a_bad_cached_rate(qapp, temp_db, rates_json):
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO currency_rates (base, rates_json, fetched_at) VALUES (?, ?, '2026-08-15')",
            (PIVOT_BASE, rates_json),
        )
    v = CurrencyConverterView()
    assert v._result.text() == "—"
    v.deleteLater()
    qapp.processEvents()


def test_cancel_threads_does_not_wait(view, monkeypatch):
    cancelled = []
    monkeypatch.setattr(RatesFetcher, "cancel", lambda self: cancelled.append(True), raising=False)
    monkeypatch.setattr(RatesFetcher, "wait", lambda *a: pytest.fail("cancel_threads() must not wait"))
    view.cancel_threads()
    assert cancelled == [True]
