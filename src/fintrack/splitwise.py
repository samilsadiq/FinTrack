"""Splitwise (read-only): balances with friends, and shared expenses used to set "My share" automatically.

What a sync does, with SPLITWISE_API_KEY set in .env:
1. Stores your balance with each friend (positive = they owe you) and your shared expenses.
2. An expense YOU paid on your card, split with others: the matching bank payment (same amount and
   currency, within 3 days) gets "My share" set to your part, so only your part counts as spending.
3. A Splitwise "settle up" payment: the matching bank transfer is tagged "Settled with friends", so it
   counts neither as spending nor as income.
4. Expenses a FRIEND paid never touch your bank. Your share of those is shown on the Splitwise page.

Your own edits always win: a bank payment you already set a share or category on is left alone.
Only the API is read; nothing is ever written to Splitwise.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime, timedelta

import httpx

from fintrack.db import SETTLED_CATEGORY
from fintrack.ingest.amounts import parse_decimal, to_minor
from fintrack.ingest.models import IngestStats

log = logging.getLogger("fintrack.splitwise")
API_URL = "https://secure.splitwise.com/api/v3.0"
MATCH_DAYS = 3
PAGE = 100

SCHEMA = """
CREATE TABLE IF NOT EXISTS splitwise_expenses (
    id              INTEGER PRIMARY KEY,           -- Splitwise expense id
    date            TEXT NOT NULL,                 -- YYYY-MM-DD
    description     TEXT NOT NULL,
    category        TEXT,
    group_name      TEXT,
    currency        TEXT NOT NULL,
    cost_minor      INTEGER NOT NULL,              -- full bill
    my_paid_minor   INTEGER NOT NULL,              -- what you paid
    my_owed_minor   INTEGER NOT NULL,              -- your share
    is_payment      INTEGER NOT NULL DEFAULT 0,    -- a settle-up, not an expense
    deleted         INTEGER NOT NULL DEFAULT 0,
    matched_txn_id  INTEGER REFERENCES transactions(id) ON DELETE SET NULL,
    updated_at      TEXT
);
CREATE INDEX IF NOT EXISTS ix_sw_date ON splitwise_expenses (date);
CREATE TABLE IF NOT EXISTS splitwise_balances (
    friend_id    INTEGER NOT NULL,
    friend_name  TEXT NOT NULL,
    currency     TEXT NOT NULL,
    amount_minor INTEGER NOT NULL,                 -- positive = they owe you
    as_of        TEXT NOT NULL,
    PRIMARY KEY (friend_id, currency)
);
"""


class SplitwiseError(RuntimeError):
    pass


def ensure_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)


class SplitwiseClient:
    def __init__(self, api_key: str, http: httpx.Client | None = None):
        self.http = http or httpx.Client(base_url=API_URL, timeout=30)
        self.headers = {"Authorization": f"Bearer {api_key}"}

    def _get(self, path: str, **params) -> dict:
        r = self.http.get(path, params=params, headers=self.headers)
        if r.status_code == 401:
            raise SplitwiseError("Splitwise rejected the API key (401). Check SPLITWISE_API_KEY in .env.")
        if r.status_code >= 400:
            raise SplitwiseError(f"Splitwise API error {r.status_code}: {r.text[:200]}")
        return r.json()

    def current_user_id(self) -> int:
        return int(self._get("/get_current_user")["user"]["id"])

    def friends(self) -> list[dict]:
        return self._get("/get_friends").get("friends", [])

    def groups(self) -> dict[int, str]:
        return {g["id"]: g.get("name") or "" for g in self._get("/get_groups").get("groups", [])}

    def expenses(self, dated_after: date) -> list[dict]:
        out: list[dict] = []
        offset = 0
        while True:
            page = self._get("/get_expenses", dated_after=dated_after.isoformat(), limit=PAGE, offset=offset)
            items = page.get("expenses", [])
            out += items
            if len(items) < PAGE:
                return out
            offset += PAGE


@dataclass
class ParsedExpense:
    id: int
    date: str
    description: str
    category: str | None
    group_id: int | None
    currency: str
    cost_minor: int
    my_paid_minor: int
    my_owed_minor: int
    is_payment: bool
    deleted: bool
    updated_at: str | None


def _minor(value, currency: str) -> int:
    return to_minor(parse_decimal(value) or 0, currency)


def parse_expense(raw: dict, me: int) -> ParsedExpense | None:
    """None when you are not part of the expense."""
    mine = next((u for u in raw.get("users", []) if int(u.get("user_id") or u.get("user", {}).get("id", -1)) == me),
                None)
    if mine is None:
        return None
    cur = (raw.get("currency_code") or "EUR").upper()
    return ParsedExpense(
        id=int(raw["id"]),
        date=(raw.get("date") or "")[:10],
        description=(raw.get("description") or "").strip(),
        category=(raw.get("category") or {}).get("name"),
        group_id=raw.get("group_id"),
        currency=cur,
        cost_minor=_minor(raw.get("cost"), cur),
        my_paid_minor=_minor(mine.get("paid_share"), cur),
        my_owed_minor=_minor(mine.get("owed_share"), cur),
        is_payment=bool(raw.get("payment")),
        deleted=bool(raw.get("deleted_at")),
        updated_at=raw.get("updated_at"),
    )


def store_expenses(conn: sqlite3.Connection, expenses: list[ParsedExpense], groups: dict[int, str]) -> IngestStats:
    stats = IngestStats()
    with conn:
        for e in expenses:
            row = conn.execute("SELECT updated_at FROM splitwise_expenses WHERE id = ?", (e.id,)).fetchone()
            if row and row["updated_at"] == e.updated_at:
                stats.duplicate += 1
                continue
            conn.execute(
                """INSERT INTO splitwise_expenses (id, date, description, category, group_name, currency, cost_minor,
                       my_paid_minor, my_owed_minor, is_payment, deleted, updated_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                   ON CONFLICT (id) DO UPDATE SET date = excluded.date, description = excluded.description,
                       category = excluded.category, group_name = excluded.group_name, currency = excluded.currency,
                       cost_minor = excluded.cost_minor, my_paid_minor = excluded.my_paid_minor,
                       my_owed_minor = excluded.my_owed_minor, is_payment = excluded.is_payment,
                       deleted = excluded.deleted, updated_at = excluded.updated_at""",
                (e.id, e.date, e.description, e.category, groups.get(e.group_id) if e.group_id else None, e.currency,
                 e.cost_minor, e.my_paid_minor, e.my_owed_minor, int(e.is_payment), int(e.deleted), e.updated_at),
            )
            if row:
                stats.reconciled += 1   # updated
            else:
                stats.new += 1
    return stats


def store_balances(conn: sqlite3.Connection, friends: list[dict], today: date) -> int:
    rows = []
    for f in friends:
        name = " ".join(p for p in (f.get("first_name"), f.get("last_name")) if p) or f"friend {f.get('id')}"
        for b in f.get("balance") or []:
            cur = (b.get("currency_code") or "EUR").upper()
            amount = _minor(b.get("amount"), cur)
            if amount:
                rows.append((int(f["id"]), name, cur, amount, today.isoformat()))
    with conn:
        conn.execute("DELETE FROM splitwise_balances")
        conn.executemany("INSERT INTO splitwise_balances VALUES (?, ?, ?, ?, ?)", rows)
    return len(rows)


def _find_bank_txn(conn: sqlite3.Connection, amount_minor: int, currency: str, day: str) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT t.id, t.share_minor, t.user_edited FROM transactions t
           WHERE t.amount_minor = ? AND t.currency = ?
             AND abs(julianday(t.posted_date) - julianday(?)) <= ?
             AND NOT EXISTS (SELECT 1 FROM splitwise_expenses s WHERE s.matched_txn_id = t.id)
           ORDER BY abs(julianday(t.posted_date) - julianday(?)), t.id LIMIT 1""",
        (amount_minor, currency, day, MATCH_DAYS, day),
    ).fetchone()


def apply_to_bank(conn: sqlite3.Connection) -> tuple[int, int]:
    """Link Splitwise items to bank transactions. Returns (shares set, settle-ups tagged)."""
    from fintrack.categorize.engine import set_category

    shares = settled = 0
    pending = conn.execute(
        """SELECT * FROM splitwise_expenses
           WHERE matched_txn_id IS NULL AND deleted = 0 AND my_paid_minor > 0 ORDER BY date"""
    ).fetchall()
    for e in pending:
        if e["is_payment"]:
            continue
        txn = _find_bank_txn(conn, -e["cost_minor"], e["currency"], e["date"])
        if txn is None:
            continue
        if txn["share_minor"] is None and not txn["user_edited"]:
            share = -e["my_owed_minor"]
            with conn:
                conn.execute("UPDATE transactions SET share_minor = ? WHERE id = ?",
                             (None if share == -e["cost_minor"] else share, txn["id"]))
            shares += 1
        with conn:
            conn.execute("UPDATE splitwise_expenses SET matched_txn_id = ? WHERE id = ?", (txn["id"], e["id"]))

    # Settle-ups: you paid a friend (money out) or a friend paid you (money in)
    payments = conn.execute(
        "SELECT * FROM splitwise_expenses WHERE matched_txn_id IS NULL AND deleted = 0 AND is_payment = 1"
    ).fetchall()
    for p in payments:
        if p["my_paid_minor"] > 0:
            amount = -p["cost_minor"]
        elif p["my_owed_minor"] > 0:
            amount = p["cost_minor"]
        else:
            continue
        txn = _find_bank_txn(conn, amount, p["currency"], p["date"])
        if txn is None:
            continue
        if not txn["user_edited"]:
            set_category(conn, txn["id"], SETTLED_CATEGORY, remember=False)
            settled += 1
        with conn:
            conn.execute("UPDATE splitwise_expenses SET matched_txn_id = ? WHERE id = ?", (txn["id"], p["id"]))
    return shares, settled


def sync(conn: sqlite3.Connection, api_key: str, since: date, today: date | None = None,
         client: SplitwiseClient | None = None) -> IngestStats:
    today = today or date.today()
    ensure_schema(conn)
    client = client or SplitwiseClient(api_key)
    me = client.current_user_id()
    groups = client.groups()
    parsed = [p for p in (parse_expense(raw, me) for raw in client.expenses(since)) if p is not None]
    stats = store_expenses(conn, parsed, groups)
    store_balances(conn, client.friends(), today)
    shares, settled = apply_to_bank(conn)
    log.info("splitwise: expenses new=%d updated=%d; bank payments given a share=%d, settle-ups tagged=%d",
             stats.new, stats.reconciled, shares, settled)
    return stats


# ---- read helpers for the dashboard and CLI ----

def balances(conn: sqlite3.Connection) -> list[sqlite3.Row]:
    ensure_schema(conn)
    return conn.execute("SELECT * FROM splitwise_balances ORDER BY amount_minor DESC").fetchall()


def friend_paid_shares(conn: sqlite3.Connection, start: date, end: date) -> list[sqlite3.Row]:
    """Your share of expenses someone else paid (they never appear in your bank)."""
    ensure_schema(conn)
    return conn.execute(
        """SELECT * FROM splitwise_expenses
           WHERE deleted = 0 AND is_payment = 0 AND my_paid_minor = 0 AND my_owed_minor > 0
             AND date BETWEEN ? AND ? ORDER BY date DESC""",
        (start.isoformat(), end.isoformat()),
    ).fetchall()


def recent_expenses(conn: sqlite3.Connection, days: int = 90, today: date | None = None) -> list[sqlite3.Row]:
    ensure_schema(conn)
    since = (today or date.today()) - timedelta(days=days)
    return conn.execute(
        "SELECT * FROM splitwise_expenses WHERE deleted = 0 AND date >= ? ORDER BY date DESC, id DESC",
        (since.isoformat(),),
    ).fetchall()


def last_sync(conn: sqlite3.Connection) -> datetime | None:
    row = conn.execute(
        "SELECT max(started_at) FROM sync_runs WHERE source = 'splitwise' AND status = 'ok'").fetchone()
    return datetime.fromisoformat(row[0]) if row and row[0] else None
