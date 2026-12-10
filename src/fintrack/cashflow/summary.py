"""Account balances and monthly income / expense / net summaries.

Transfers between your own accounts are excluded from income and expenses. Uncategorized money
in counts as income and uncategorized money out as expense, so totals always add up.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass, field
from datetime import date, timedelta

from fintrack.cashflow.fx import RateTable

# When two balance snapshots share a date, trust the bank API over a statement over an alert email.
SNAPSHOT_RANK = {"enable_banking": 0, "statement": 1}


@dataclass
class AccountBalance:
    account_id: int
    key: str
    name: str
    currency: str
    balance_minor: int
    snapshot_date: date | None   # bank-reported balance this is anchored to (None: computed from opening balance)
    snapshot_source: str | None


def current_balances(conn: sqlite3.Connection, today: date | None = None) -> list[AccountBalance]:
    today = today or date.today()
    out = []
    for a in conn.execute("SELECT id, key, name, currency, opening_balance_minor FROM accounts ORDER BY id"):
        snaps = conn.execute(
            "SELECT as_of, amount_minor, source FROM account_balances WHERE account_id = ? AND as_of <= ?",
            (a["id"], today.isoformat()),
        ).fetchall()
        if snaps:
            snap = min(snaps, key=lambda s: (-date.fromisoformat(s["as_of"]).toordinal(), SNAPSHOT_RANK.get(s["source"], 9)))
            after = conn.execute(
                "SELECT coalesce(sum(amount_minor), 0) FROM transactions WHERE account_id = ? AND posted_date > ? AND posted_date <= ?",
                (a["id"], snap["as_of"], today.isoformat()),
            ).fetchone()[0]
            out.append(AccountBalance(a["id"], a["key"], a["name"], a["currency"], snap["amount_minor"] + after,
                                      date.fromisoformat(snap["as_of"]), snap["source"]))
        else:
            total = conn.execute(
                "SELECT coalesce(sum(amount_minor), 0) FROM transactions WHERE account_id = ? AND posted_date <= ?",
                (a["id"], today.isoformat()),
            ).fetchone()[0]
            out.append(AccountBalance(a["id"], a["key"], a["name"], a["currency"], a["opening_balance_minor"] + total, None, None))
    return out


def balance_history(conn: sqlite3.Connection, balance: AccountBalance, start: date, today: date) -> list[tuple[date, int]]:
    """End-of-day balance for each day from start to today, walking back from the current balance."""
    by_day: dict[str, int] = {
        r[0]: r[1] for r in conn.execute(
            """SELECT posted_date, sum(amount_minor) FROM transactions
               WHERE account_id = ? AND posted_date > ? AND posted_date <= ? GROUP BY posted_date""",
            (balance.account_id, start.isoformat(), today.isoformat()),
        )
    }
    points = []
    running = balance.balance_minor
    d = today
    while d >= start:
        points.append((d, running))
        running -= by_day.get(d.isoformat(), 0)
        d -= timedelta(days=1)
    return list(reversed(points))


@dataclass
class MonthFlow:
    month: str          # YYYY-MM
    currency: str
    income: int = 0     # money in (minor units, positive)
    expenses: int = 0   # money out on spending (positive number)
    investments: int = 0
    by_category: dict[str, int] = field(default_factory=dict)  # signed totals per category name

    @property
    def net(self) -> int:
        return self.income - self.expenses - self.investments


def month_list(end: date, count: int) -> list[str]:
    y, m = end.year, end.month
    months = []
    for _ in range(count):
        months.append(f"{y:04d}-{m:02d}")
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return list(reversed(months))


def monthly_cashflow(conn: sqlite3.Connection, months: list[str], *, combined_currency: str | None = None,
                     rates: RateTable | None = None) -> list[MonthFlow]:
    """One MonthFlow per (month, currency). With combined_currency, every amount is converted at its
    transaction date's ECB rate and there is one MonthFlow per month."""
    if not months:
        return []
    if combined_currency and rates is None:
        rates = RateTable(conn)
    first, last = months[0], months[-1]
    rows = conn.execute(
        """SELECT t.posted_date, coalesce(t.share_minor, t.amount_minor) AS amount_minor, t.currency,
                  c.name AS category, c.kind
           FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
           WHERE t.is_transfer = 0 AND substr(t.posted_date, 1, 7) BETWEEN ? AND ?""",
        (first, last),
    ).fetchall()
    flows: dict[tuple[str, str], MonthFlow] = {}
    currencies = {combined_currency} if combined_currency else {r["currency"] for r in rows} or set()
    for m in months:
        for cur in currencies:
            flows[(m, cur)] = MonthFlow(m, cur)
    for r in rows:
        amount, cur = r["amount_minor"], r["currency"]
        if combined_currency:
            amount = rates.convert(amount, cur, combined_currency, date.fromisoformat(r["posted_date"]))
            cur = combined_currency
        flow = flows[(r["posted_date"][:7], cur)]
        kind = r["kind"] or ("income" if amount > 0 else "expense")
        if kind == "income":
            flow.income += amount
        elif kind == "investment":
            flow.investments -= amount
        else:
            flow.expenses -= amount
        name = r["category"] or "Uncategorized"
        flow.by_category[name] = flow.by_category.get(name, 0) + amount
    return sorted(flows.values(), key=lambda f: (f.month, f.currency))
