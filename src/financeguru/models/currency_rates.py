from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


def usable_rates(raw: Mapping) -> dict[str, Decimal]:
    """The entries of ``raw`` that can actually be converted with.

    Every rate is a divisor for some currency pair, so a zero, negative, NaN or
    infinite one is dropped rather than stored. Applied both to the API response
    and to the cache, which outlives whatever version wrote it.
    """
    rates: dict[str, Decimal] = {}
    for code, value in raw.items():
        try:
            rate = Decimal(str(value))
        except InvalidOperation:
            continue
        if rate.is_finite() and rate > 0:
            rates[code] = rate
    return rates


@dataclass
class CurrencyRates:
    """A cached exchange-rate snapshot, relative to one pivot currency.

    ``rates`` maps a 3-letter currency code to its value relative to 1 unit of
    ``base`` (``base`` itself included with rate ``Decimal("1")``), so the
    conversion between any two listed currencies is a single cross-rate
    division — ``amount * rates[to] / rates[from]`` — rather than a fetch per
    currency pair. ``fetched_at`` is the rate table's effective date
    (``YYYY-MM-DD``, as reported by the API), not necessarily today — it's
    what a cache-hit or offline fallback shows the user as "Rates as of …".

    Unlike the row-backed models (``Bill``, ``Expense``, …) this isn't a table
    of editable records with an id — it's a singleton cache keyed by ``base``,
    so there's no ``id`` field to round-trip.
    """

    base: str
    rates: dict[str, Decimal]
    fetched_at: str
