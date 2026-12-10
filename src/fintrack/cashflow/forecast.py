"""30-day balance forecast per account:

    balance(day) = current balance
                 + expected recurring items due up to that day (not ignored, not lapsed)
                 + day count × average daily discretionary spend

Discretionary spend = money out over the trailing 90 days (or the account's history if shorter,
at least 14 days), excluding recurring items and transfers. Irregular income is not projected,
so the forecast leans cautious.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta

from fintrack.cashflow.fx import RateTable
from fintrack.cashflow.recurring import Upcoming, upcoming
from fintrack.cashflow.summary import AccountBalance, current_balances

WINDOW_DAYS = 90
MIN_WINDOW_DAYS = 14


@dataclass
class AccountForecast:
    account_id: int
    key: str
    name: str
    currency: str
    start_balance: int
    daily_discretionary: int              # minor units per day, <= 0
    events: list[Upcoming] = field(default_factory=list)
    points: list[tuple[date, int]] = field(default_factory=list)   # (day, projected balance), day 0 = today

    @property
    def end_balance(self) -> int:
        return self.points[-1][1]

    @property
    def lowest(self) -> tuple[date, int]:
        return min(self.points, key=lambda p: (p[1], p[0]))


def daily_discretionary(conn: sqlite3.Connection, account_id: int, today: date) -> int:
    first = conn.execute("SELECT min(posted_date) FROM transactions WHERE account_id = ?", (account_id,)).fetchone()[0]
    if not first:
        return 0
    start = max(today - timedelta(days=WINDOW_DAYS), date.fromisoformat(first))
    span = max((today - start).days + 1, MIN_WINDOW_DAYS)
    total = conn.execute(
        """SELECT coalesce(sum(coalesce(share_minor, amount_minor)), 0) FROM transactions
           WHERE account_id = ? AND posted_date BETWEEN ? AND ? AND amount_minor < 0
             AND is_transfer = 0 AND recurring_id IS NULL""",
        (account_id, start.isoformat(), today.isoformat()),
    ).fetchone()[0]
    return round(total / span)


def forecast_account(conn: sqlite3.Connection, balance: AccountBalance, today: date, days: int = 30) -> AccountForecast:
    events = upcoming(conn, today, days, balance.account_id)
    per_day: dict[date, int] = {}
    for e in events:
        when = max(e.due, today + timedelta(days=1))   # due today / overdue and not yet seen: expect it tomorrow
        per_day[when] = per_day.get(when, 0) + e.amount_minor
    disc = daily_discretionary(conn, balance.account_id, today)
    running = balance.balance_minor
    points = [(today, running)]
    for i in range(1, days + 1):
        d = today + timedelta(days=i)
        running += disc + per_day.get(d, 0)
        points.append((d, running))
    return AccountForecast(balance.account_id, balance.key, balance.name, balance.currency, balance.balance_minor,
                           disc, events, points)


def forecast_all(conn: sqlite3.Connection, today: date, days: int = 30) -> list[AccountForecast]:
    return [forecast_account(conn, b, today, days) for b in current_balances(conn, today)]


def combined_forecast(forecasts: list[AccountForecast], currency: str, rates: RateTable | None,
                      today: date) -> list[tuple[date, int]]:
    """Sum of all accounts in one currency. Other currencies are converted at today's rate (future rates are
    unknown); rates may be None when every account is already in `currency`."""
    if not forecasts:
        return []
    totals = [0] * len(forecasts[0].points)
    for f in forecasts:
        for i, (_, bal) in enumerate(f.points):
            totals[i] += bal if f.currency == currency else rates.convert(bal, f.currency, currency, today)
    return [(forecasts[0].points[i][0], t) for i, t in enumerate(totals)]
