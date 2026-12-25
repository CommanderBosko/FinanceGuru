import json

from financeguru.db import get_connection
from financeguru.models.currency_rates import CurrencyRates, usable_rates


def get_cached(base: str) -> CurrencyRates | None:
    """The cached table for ``base``, or None if there is none that can be used.

    The converter tab reads this while the main window is being built, so a
    damaged row must look like an empty cache (it is re-fetched anyway) instead
    of raising and stopping the whole app from opening.
    """
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM currency_rates WHERE base=?", (base,)
        ).fetchone()
    return _row_to_rates(row) if row is not None else None


def save(rates: CurrencyRates) -> None:
    rates_json = json.dumps({code: str(value) for code, value in rates.rates.items()})
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO currency_rates (base, rates_json, fetched_at) VALUES (?, ?, ?)"
            " ON CONFLICT(base) DO UPDATE SET"
            " rates_json=excluded.rates_json, fetched_at=excluded.fetched_at",
            (rates.base, rates_json, rates.fetched_at),
        )


def _row_to_rates(row) -> CurrencyRates | None:
    try:
        raw = json.loads(row["rates_json"])
    except ValueError:
        return None
    rates = usable_rates(raw) if isinstance(raw, dict) else {}
    if not rates:
        return None
    return CurrencyRates(base=row["base"], rates=rates, fetched_at=row["fetched_at"])
