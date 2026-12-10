"""Read/write helpers the dashboard uses: spending, merchants, budgets, sync status, transactions."""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from fintrack.cashflow.fx import RateTable
from fintrack.cashflow.summary import monthly_cashflow

SPEND_KINDS = ("expense",)


def prev_month(month: str) -> str:
    y, m = int(month[:4]), int(month[5:])
    return f"{y - 1}-12" if m == 1 else f"{y}-{m - 1:02d}"


def _expense_names(conn: sqlite3.Connection) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM categories WHERE kind = 'expense'")} | {"Uncategorized"}


def category_spend(conn: sqlite3.Connection, month: str, currency: str, *, combined: bool = False,
                   rates: RateTable | None = None) -> dict[str, int]:
    """Spending per expense category for one month, as positive minor units (refunds net off).
    currency: an account currency, or the reporting currency when combined=True."""
    flows = monthly_cashflow(conn, [month], combined_currency=currency if combined else None, rates=rates)
    flow = next((f for f in flows if f.currency == currency), None)
    if flow is None:
        return {}
    names = _expense_names(conn)
    out = {}
    for name, signed in flow.by_category.items():
        if name in names and signed < 0:
            out[name] = -signed
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


def category_trend(conn: sqlite3.Connection, months: list[str], currency: str, *, combined: bool = False,
                   rates: RateTable | None = None) -> tuple[list[str], dict[str, list[int]]]:
    """(months kept, spending per expense category for each kept month, oldest first). Same rules as
    category_spend (your share counted, refunds net off, a month with net refunds shows 0).
    Months before your first transaction are dropped so lines don't start with fake zeros."""
    first = conn.execute("SELECT min(substr(posted_date, 1, 7)) FROM transactions").fetchone()[0]
    months = [m for m in months if first and m >= first]
    flows = {f.month: f for f in monthly_cashflow(conn, months, combined_currency=currency if combined else None,
                                                  rates=rates) if f.currency == currency}
    names = _expense_names(conn)
    out: dict[str, list[int]] = {}
    for i, m in enumerate(months):
        flow = flows.get(m)
        for name, signed in (flow.by_category.items() if flow else []):
            if name in names and signed < 0:
                out.setdefault(name, [0] * len(months))[i] = -signed
    return months, dict(sorted(out.items(), key=lambda kv: -sum(kv[1])))


@dataclass
class MerchantSpend:
    merchant: str
    spend: int        # positive minor units
    count: int


def shares(spend: dict[str, int], exclude: set[str] | frozenset = frozenset()) -> dict[str, float]:
    """Each remaining category's fraction of total spending, after leaving out `exclude`."""
    kept = {k: v for k, v in spend.items() if k not in exclude and v > 0}
    total = sum(kept.values())
    return {k: v / total for k, v in kept.items()} if total else {}


def top_merchants(conn: sqlite3.Connection, start: date, end: date, currency: str, *, combined: bool = False,
                  rates: RateTable | None = None, limit: int = 10,
                  exclude_categories: set[str] | frozenset = frozenset()) -> list[MerchantSpend]:
    """Biggest merchants by money out (transfers, investments and excluded categories left out)."""
    if combined and rates is None:
        rates = RateTable(conn)
    sql = """SELECT t.merchant, coalesce(t.share_minor, t.amount_minor) AS amount_minor, t.currency, t.posted_date,
                    coalesce(c.name, 'Uncategorized') AS category FROM transactions t
             LEFT JOIN categories c ON c.id = t.category_id
             WHERE t.is_transfer = 0 AND t.amount_minor < 0 AND coalesce(c.kind, 'expense') = 'expense'
               AND t.posted_date BETWEEN ? AND ?"""
    params: list = [start.isoformat(), end.isoformat()]
    if not combined:
        sql += " AND t.currency = ?"
        params.append(currency)
    totals: dict[str, list[int]] = {}
    for r in conn.execute(sql, params):
        if r["category"] in exclude_categories:
            continue
        amount = -r["amount_minor"]
        if combined:
            amount = rates.convert(amount, r["currency"], currency, date.fromisoformat(r["posted_date"]))
        key = r["merchant"] or "Unknown"
        t = totals.setdefault(key, [0, 0])
        t[0] += amount
        t[1] += 1
    ranked = sorted(totals.items(), key=lambda kv: -kv[1][0])[:limit]
    return [MerchantSpend(m, s, n) for m, (s, n) in ranked]


@dataclass
class CategoryLine:
    id: int
    posted_date: str
    account_name: str
    merchant: str | None
    description_raw: str
    amount_minor: int         # full amount, in the transaction's currency
    currency: str
    share_minor: int | None   # your part, if you split it
    counted_minor: int        # what this adds to the category, in the report currency (negative = spending)
    category: str
    recurring_id: int | None


def category_transactions(conn: sqlite3.Connection, month: str, category: str, currency: str, *,
                          combined: bool = False, rates: RateTable | None = None) -> list[CategoryLine]:
    """The transactions behind one category's total for a month, using the same rules as category_spend
    (transfers left out, your share counted, refunds net off): -sum(counted_minor) is that total."""
    if combined and rates is None:
        rates = RateTable(conn)
    where = "c.id IS NULL" if category == "Uncategorized" else "c.name = ?"
    params: list = [] if category == "Uncategorized" else [category]
    sql = f"""SELECT t.id, t.posted_date, a.name AS account_name, t.merchant, t.description_raw, t.amount_minor,
                     t.share_minor, t.currency, coalesce(c.name, 'Uncategorized') AS category, t.recurring_id
              FROM transactions t JOIN accounts a ON a.id = t.account_id
              LEFT JOIN categories c ON c.id = t.category_id
              WHERE t.is_transfer = 0 AND substr(t.posted_date, 1, 7) = ? AND {where}"""
    params.insert(0, month)
    if not combined:
        sql += " AND t.currency = ?"
        params.append(currency)
    out = []
    for r in conn.execute(sql + " ORDER BY t.posted_date DESC, t.id DESC", params):
        counted = r["share_minor"] if r["share_minor"] is not None else r["amount_minor"]
        if combined:
            counted = rates.convert(counted, r["currency"], currency, date.fromisoformat(r["posted_date"]))
        out.append(CategoryLine(r["id"], r["posted_date"], r["account_name"], r["merchant"], r["description_raw"],
                                r["amount_minor"], r["currency"], r["share_minor"], counted, r["category"],
                                r["recurring_id"]))
    return out


# ---------- budgets ----------
# A budget set for a month applies to that month and every later month until changed.

def set_budget(conn: sqlite3.Connection, category: str, month: str, amount_minor: int, currency: str) -> None:
    """amount_minor = 0 removes the budget from that month on."""
    cat = conn.execute("SELECT id FROM categories WHERE name = ?", (category,)).fetchone()
    if cat is None:
        raise KeyError(f"Unknown category: {category}")
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO budgets (category_id, month, amount_minor, currency) VALUES (?, ?, ?, ?)",
            (cat["id"], month, max(amount_minor, 0), currency),
        )


def budgets_for(conn: sqlite3.Connection, month: str, currency: str) -> dict[str, int]:
    rows = conn.execute(
        """SELECT c.name, b.amount_minor FROM budgets b JOIN categories c ON c.id = b.category_id
           WHERE b.currency = ? AND b.month = (
               SELECT max(b2.month) FROM budgets b2
               WHERE b2.category_id = b.category_id AND b2.currency = b.currency AND b2.month <= ?)""",
        (currency, month),
    ).fetchall()
    return {r["name"]: r["amount_minor"] for r in rows if r["amount_minor"] > 0}


@dataclass
class BudgetLine:
    category: str
    budget: int
    actual: int

    @property
    def remaining(self) -> int:
        return self.budget - self.actual

    @property
    def share(self) -> float:
        return self.actual / self.budget if self.budget else 0.0

    @property
    def over(self) -> bool:
        return self.actual > self.budget


def budget_vs_actual(conn: sqlite3.Connection, month: str, currency: str) -> list[BudgetLine]:
    budgets = budgets_for(conn, month, currency)
    spend = category_spend(conn, month, currency)
    lines = [BudgetLine(cat, amount, spend.get(cat, 0)) for cat, amount in budgets.items()]
    return sorted(lines, key=lambda b: -b.share)


# ---------- status ----------

@dataclass
class SyncStatus:
    last_success: datetime | None
    failing_sources: list[tuple[str, str]]      # (source, error) where the latest run failed


def sync_status(conn: sqlite3.Connection) -> SyncStatus:
    last = conn.execute(
        "SELECT max(finished_at) FROM sync_runs WHERE status = 'ok' AND source != 'fx'"
    ).fetchone()[0]
    failing = []
    for r in conn.execute(
        """SELECT s.source, s.status, s.error FROM sync_runs s
           WHERE s.id = (SELECT max(id) FROM sync_runs s2 WHERE s2.source = s.source)"""
    ):
        if r["status"] == "error":
            failing.append((r["source"], r["error"] or ""))
    return SyncStatus(datetime.fromisoformat(last) if last else None, failing)


def consent_warnings(conn: sqlite3.Connection, today: date, within_days: int = 14) -> list[tuple[str, date]]:
    out = []
    for r in conn.execute(
        "SELECT a.name, c.valid_until FROM bank_consents c JOIN accounts a ON a.id = c.account_id"
    ):
        until = datetime.fromisoformat(r["valid_until"].replace("Z", "+00:00")).date()
        if until <= today + timedelta(days=within_days):
            out.append((r["name"], until))
    return out


def attention_counts(conn: sqlite3.Connection) -> dict[str, int]:
    row = conn.execute(
        """SELECT sum(needs_review) AS review,
                  sum(CASE WHEN category_id IS NULL AND is_transfer = 0 THEN 1 ELSE 0 END) AS uncategorized
           FROM transactions"""
    ).fetchone()
    return {"needs_review": row["review"] or 0, "uncategorized": row["uncategorized"] or 0}


# ---------- transactions ----------

def transactions(conn: sqlite3.Connection, *, start: date | None = None, end: date | None = None,
                 account_keys: list[str] | None = None, category: str | None = None,
                 search: str | None = None, limit: int = 2000) -> list[sqlite3.Row]:
    """category: a category name, 'Uncategorized', 'Transfers', or None for all."""
    where, params = ["1 = 1"], []
    if start:
        where.append("t.posted_date >= ?")
        params.append(start.isoformat())
    if end:
        where.append("t.posted_date <= ?")
        params.append(end.isoformat())
    if account_keys:
        where.append(f"a.key IN ({','.join('?' * len(account_keys))})")
        params += account_keys
    if category == "Uncategorized":
        where.append("t.category_id IS NULL AND t.is_transfer = 0")
    elif category == "Transfers":
        where.append("t.is_transfer = 1")
    elif category:
        where.append("c.name = ?")
        params.append(category)
    if search:
        where.append("(t.description_raw LIKE ? OR t.merchant LIKE ?)")
        params += [f"%{search}%"] * 2
    return conn.execute(
        f"""SELECT t.id, t.posted_date, a.key AS account, a.name AS account_name, t.merchant, t.description_raw,
                   t.amount_minor, t.currency, c.name AS category, t.category_source, t.is_transfer,
                   t.needs_review, t.reconciled, t.source, t.recurring_id, t.share_minor
            FROM transactions t JOIN accounts a ON a.id = t.account_id
            LEFT JOIN categories c ON c.id = t.category_id
            WHERE {' AND '.join(where)}
            ORDER BY t.posted_date DESC, t.id DESC LIMIT ?""",
        (*params, limit),
    ).fetchall()
