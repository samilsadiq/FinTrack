"""ECB reference rates (via the free Frankfurter API) for the combined-currency view.

Only dates and currency codes are sent; no personal data. Rates are stored with base EUR.
Weekends and holidays have no ECB rate, so a date uses the most recent earlier rate.
"""

from __future__ import annotations

import bisect
import logging
import sqlite3
from datetime import date, timedelta

import httpx

log = logging.getLogger("fintrack.fx")

DEFAULT_API = "https://api.frankfurter.dev/v1"
BASE = "EUR"


class MissingRate(LookupError):
    pass


def fetch_rates(conn: sqlite3.Connection, start: date, end: date, quotes: list[str],
                api_url: str = DEFAULT_API, http: httpx.Client | None = None) -> int:
    quotes = sorted({q for q in quotes if q != BASE})
    if not quotes or start > end:
        return 0
    client = http or httpx.Client(timeout=20)
    r = client.get(f"{api_url}/{start.isoformat()}..{end.isoformat()}", params={"base": BASE, "symbols": ",".join(quotes)})
    r.raise_for_status()
    data = r.json()
    rows = [(d, BASE, q, float(rate)) for d, by_quote in data.get("rates", {}).items() for q, rate in by_quote.items()]
    with conn:
        conn.executemany("INSERT OR REPLACE INTO fx_rates (date, base, quote, rate) VALUES (?, ?, ?, ?)", rows)
    return len(rows)


def update_rates(conn: sqlite3.Connection, reporting_currency: str, today: date,
                 api_url: str = DEFAULT_API, http: httpx.Client | None = None) -> int:
    """Fetch rates from the last stored date (or the first transaction) up to today."""
    currencies = {r[0] for r in conn.execute("SELECT DISTINCT currency FROM accounts")} | {reporting_currency}
    quotes = sorted(currencies - {BASE})
    if not quotes:
        return 0
    last = conn.execute(
        f"SELECT min(d) FROM (SELECT max(date) AS d FROM fx_rates WHERE base = ? AND quote IN ({','.join('?' * len(quotes))}) GROUP BY quote)",
        (BASE, *quotes),
    ).fetchone()[0]
    have_all = conn.execute(
        f"SELECT count(DISTINCT quote) FROM fx_rates WHERE base = ? AND quote IN ({','.join('?' * len(quotes))})",
        (BASE, *quotes),
    ).fetchone()[0] == len(quotes)
    if last and have_all:
        start = date.fromisoformat(last) - timedelta(days=3)  # small overlap; rows are replaced
    else:
        first_txn = conn.execute("SELECT min(posted_date) FROM transactions").fetchone()[0]
        start = date.fromisoformat(first_txn) - timedelta(days=7) if first_txn else today - timedelta(days=30)
    return fetch_rates(conn, start, today, quotes, api_url, http)


class RateTable:
    """All stored rates in memory, for converting many amounts quickly."""

    def __init__(self, conn: sqlite3.Connection):
        self._dates: dict[str, list[str]] = {}
        self._rates: dict[str, list[float]] = {}
        for r in conn.execute("SELECT date, quote, rate FROM fx_rates WHERE base = ? ORDER BY quote, date", (BASE,)):
            self._dates.setdefault(r["quote"], []).append(r["date"])
            self._rates.setdefault(r["quote"], []).append(r["rate"])

    def has(self, currency: str) -> bool:
        return currency == BASE or currency in self._dates

    def rate(self, currency: str, on: date) -> float:
        """Units of `currency` per 1 EUR on (or most recently before) `on`."""
        if currency == BASE:
            return 1.0
        dates = self._dates.get(currency)
        if not dates:
            raise MissingRate(f"No {BASE}->{currency} rates stored. Run `fintrack fx-update`.")
        i = bisect.bisect_right(dates, on.isoformat()) - 1
        return self._rates[currency][max(i, 0)]  # before the first stored date: use the earliest

    def convert(self, amount_minor: int, from_currency: str, to_currency: str, on: date) -> int:
        if from_currency == to_currency:
            return amount_minor
        eur = amount_minor / self.rate(from_currency, on)
        return round(eur * self.rate(to_currency, on))
