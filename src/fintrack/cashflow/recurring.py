"""Detect recurring payments and income (subscriptions, rent, EMIs, salary, regular top-ups).

A pattern is: same account, same merchant, same direction, at least 3 occurrences on a regular
interval (weekly / monthly / quarterly / yearly), with amounts within ±10% of their median.
Transfers are included because they move money out of one account on a schedule; they still
never count as income or spending in the cash-flow summaries.
"""

from __future__ import annotations

import calendar
import sqlite3
import statistics
from dataclasses import dataclass, field
from datetime import date, timedelta

from fintrack.ingest.normalize import merchant_key

MIN_OCCURRENCES = 3
AMOUNT_TOLERANCE = 0.10
REGULAR_SHARE = 0.75            # share of gaps / amounts that must fit the pattern
CADENCES = {                    # name: (typical gap in days, tolerance in days, months to add)
    "weekly": (7, 1, 0),
    "monthly": (30.4, 4, 1),
    "quarterly": (91, 8, 3),
    "yearly": (365, 12, 12),
}


def add_months(d: date, months: int) -> date:
    y, m = divmod(d.month - 1 + months, 12)
    year, month = d.year + y, m + 1
    return date(year, month, min(d.day, calendar.monthrange(year, month)[1]))


def advance(d: date, cadence: str) -> date:
    return d + timedelta(days=7) if cadence == "weekly" else add_months(d, CADENCES[cadence][2])


def grace_days(cadence: str) -> int:
    """How late a payment can be before we stop expecting it."""
    return max(7, int(CADENCES[cadence][0] / 2))


@dataclass
class Pattern:
    account_id: int
    merchant: str               # merchant key (upper-case)
    cadence: str
    expected_amount_minor: int
    currency: str
    last_seen: date
    next_due: date
    category_id: int | None
    txn_ids: list[int] = field(default_factory=list)


def _cadence_for(gaps: list[int]) -> str | None:
    for name, (days, tol, _) in CADENCES.items():
        fitting = sum(1 for g in gaps if abs(g - days) <= tol)
        if fitting / len(gaps) >= REGULAR_SHARE and abs(statistics.median(gaps) - days) <= tol:
            return name
    return None


def detect_patterns(conn: sqlite3.Connection) -> list[Pattern]:
    rows = conn.execute(
        """SELECT id, account_id, posted_date, amount_minor, currency, merchant, category_id
           FROM transactions WHERE merchant IS NOT NULL AND merchant != '' ORDER BY posted_date, id"""
    ).fetchall()
    groups: dict[tuple, list] = {}
    for r in rows:
        key = (r["account_id"], merchant_key(r["merchant"]), r["amount_minor"] < 0, r["currency"])
        groups.setdefault(key, []).append(r)

    patterns = []
    for (account_id, merchant, _, currency), members in groups.items():
        by_day: dict[str, list] = {}
        for r in members:
            by_day.setdefault(r["posted_date"], []).append(r)
        if len(by_day) < MIN_OCCURRENCES:
            continue
        days = sorted(by_day)
        dates = [date.fromisoformat(d) for d in days]
        amounts = [sum(r["amount_minor"] for r in by_day[d]) for d in days]
        cadence = _cadence_for([(b - a).days for a, b in zip(dates, dates[1:])])
        if cadence is None:
            continue
        median = statistics.median(amounts)
        close = sum(1 for a in amounts if abs(a - median) <= abs(median) * AMOUNT_TOLERANCE)
        if close / len(amounts) < REGULAR_SHARE:
            continue
        last_rows = by_day[days[-1]]
        patterns.append(Pattern(
            account_id=account_id, merchant=merchant, cadence=cadence,
            expected_amount_minor=round(statistics.median(amounts[-3:])), currency=currency,
            last_seen=dates[-1], next_due=advance(dates[-1], cadence),
            category_id=last_rows[-1]["category_id"], txn_ids=[r["id"] for r in members],
        ))
    return patterns


def detect_recurring(conn: sqlite3.Connection) -> tuple[int, int]:
    """Upsert detected patterns (keeping your confirm / ignore choice) and link their transactions.
    Returns (new patterns, updated patterns)."""
    new = updated = 0
    with conn:
        for p in detect_patterns(conn):
            # Payments already linked to an item you own (added, edited or renamed): keep them there
            owned = conn.execute(
                f"""SELECT r.id FROM transactions t JOIN recurring r ON r.id = t.recurring_id
                    WHERE r.last_seen IS NULL AND t.id IN ({','.join('?' * len(p.txn_ids))}) LIMIT 1""",
                p.txn_ids,
            ).fetchone()
            if owned:
                conn.executemany("UPDATE transactions SET recurring_id = ? WHERE id = ?",
                                 [(owned["id"], t) for t in p.txn_ids])
                continue
            existing = conn.execute(
                "SELECT id, last_seen FROM recurring WHERE account_id = ? AND merchant = ? AND cadence = ?",
                (p.account_id, p.merchant, p.cadence),
            ).fetchone()
            if existing and existing["last_seen"] is None:
                rec_id = existing["id"]  # yours (added or edited): keep your values, just link the payments
            elif existing:
                rec_id = existing["id"]
                conn.execute(
                    """UPDATE recurring SET expected_amount_minor = ?, currency = ?, last_seen = ?, next_due = ?,
                       category_id = ? WHERE id = ?""",
                    (p.expected_amount_minor, p.currency, p.last_seen.isoformat(), p.next_due.isoformat(),
                     p.category_id, rec_id),
                )
                updated += 1
            else:
                rec_id = conn.execute(
                    """INSERT INTO recurring (account_id, merchant, category_id, cadence, expected_amount_minor, currency,
                                              last_seen, next_due) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (p.account_id, p.merchant, p.category_id, p.cadence, p.expected_amount_minor, p.currency,
                     p.last_seen.isoformat(), p.next_due.isoformat()),
                ).lastrowid
                new += 1
            conn.executemany("UPDATE transactions SET recurring_id = ? WHERE id = ?", [(rec_id, t) for t in p.txn_ids])
    return new, updated


def add_manual(conn: sqlite3.Connection, account_id: int, name: str, amount_minor: int, currency: str,
               cadence: str, next_due: date, category_id: int | None = None) -> int:
    """A recurring item you enter yourself (e.g. a fixed monthly inflow). Stored as confirmed with no
    last_seen; such items roll forward on their own instead of lapsing. Adding the same name, account and
    cadence again updates it."""
    if cadence not in CADENCES:
        raise ValueError(f"cadence must be one of {sorted(CADENCES)}")
    if amount_minor == 0:
        raise ValueError("amount can't be zero")
    key = merchant_key(name)
    if not key:
        raise ValueError("name can't be empty")
    with conn:
        conn.execute(
            """INSERT INTO recurring (account_id, merchant, category_id, cadence, expected_amount_minor, currency,
                                      last_seen, next_due, status)
               VALUES (?, ?, ?, ?, ?, ?, NULL, ?, 'confirmed')
               ON CONFLICT (account_id, merchant, cadence) DO UPDATE SET
                   category_id = excluded.category_id, expected_amount_minor = excluded.expected_amount_minor,
                   currency = excluded.currency, next_due = excluded.next_due, status = 'confirmed'""",
            (account_id, key, category_id, cadence, amount_minor, currency, next_due.isoformat()),
        )
        return conn.execute("SELECT id FROM recurring WHERE account_id = ? AND merchant = ? AND cadence = ?",
                            (account_id, key, cadence)).fetchone()["id"]


def update_item(conn: sqlite3.Connection, recurring_id: int, *, name: str, amount_minor: int, cadence: str,
                next_due: date, category_id: int | None, status: str) -> None:
    """Your edit of a recurring item. It becomes yours (last_seen cleared), so nightly detection no longer
    overwrites it, and it rolls forward on its own."""
    if cadence not in CADENCES:
        raise ValueError(f"cadence must be one of {sorted(CADENCES)}")
    if status not in ("detected", "confirmed", "ignored"):
        raise ValueError("status must be detected, confirmed or ignored")
    if amount_minor == 0:
        raise ValueError("amount can't be zero")
    key = merchant_key(name)
    if not key:
        raise ValueError("name can't be empty")
    with conn:
        try:
            conn.execute(
                """UPDATE recurring SET merchant = ?, expected_amount_minor = ?, cadence = ?, next_due = ?,
                       category_id = ?, status = ?, last_seen = NULL WHERE id = ?""",
                (key, amount_minor, cadence, next_due.isoformat(), category_id,
                 "confirmed" if status == "detected" else status, recurring_id),
            )
        except sqlite3.IntegrityError as e:
            raise ValueError(f"There is already a {cadence} item called '{name}' on this account.") from e


def recurring_from_transaction(conn: sqlite3.Connection, txn_id: int, cadence: str = "monthly") -> int:
    """Treat a transaction as recurring: create (or update) your item from it, projected from its date, and
    link the transaction so the forecast's day-to-day spending estimate doesn't count it twice."""
    t = conn.execute(
        "SELECT account_id, merchant, description_raw, amount_minor, currency, category_id, posted_date "
        "FROM transactions WHERE id = ?", (txn_id,),
    ).fetchone()
    if t is None:
        raise KeyError(f"No transaction with id {txn_id}")
    name = t["merchant"] or t["description_raw"][:60]
    rec = add_manual(conn, t["account_id"], name, t["amount_minor"], t["currency"], cadence,
                     advance(date.fromisoformat(t["posted_date"]), cadence), t["category_id"])
    with conn:
        conn.execute("UPDATE transactions SET recurring_id = ? WHERE id = ?", (rec, txn_id))
    return rec


def remove(conn: sqlite3.Connection, recurring_id: int) -> bool:
    """Delete a recurring item (detected ones may reappear if the pattern continues; use 'ignored' to stop that)."""
    with conn:
        conn.execute("UPDATE transactions SET recurring_id = NULL WHERE recurring_id = ?", (recurring_id,))
        return conn.execute("DELETE FROM recurring WHERE id = ?", (recurring_id,)).rowcount > 0


def set_status(conn: sqlite3.Connection, recurring_id: int, status: str) -> bool:
    if status not in ("detected", "confirmed", "ignored"):
        raise ValueError("status must be detected, confirmed or ignored")
    with conn:
        return conn.execute("UPDATE recurring SET status = ? WHERE id = ?", (status, recurring_id)).rowcount > 0


@dataclass
class Upcoming:
    due: date
    recurring_id: int
    account_id: int
    merchant: str
    amount_minor: int
    currency: str
    cadence: str
    status: str
    overdue: bool = False


def upcoming(conn: sqlite3.Connection, today: date, days: int = 30, account_id: int | None = None) -> list[Upcoming]:
    """Expected occurrences from today to today + days. Ignored patterns are skipped; a payment up to
    `grace_days` late is listed as overdue; anything later is treated as stopped."""
    end = today + timedelta(days=days)
    sql = "SELECT * FROM recurring WHERE status != 'ignored'"
    params: tuple = ()
    if account_id is not None:
        sql += " AND account_id = ?"
        params = (account_id,)
    out = []
    for r in conn.execute(sql, params):
        due = date.fromisoformat(r["next_due"])
        if r["last_seen"] is None:
            # Entered by hand: no transactions to confirm it, so just roll forward to the next date
            while due < today:
                due = advance(due, r["cadence"])
        elif due < today - timedelta(days=grace_days(r["cadence"])):
            continue  # detected item that stopped appearing
        overdue = due < today
        while due <= end:
            out.append(Upcoming(max(due, today), r["id"], r["account_id"], r["merchant"], r["expected_amount_minor"],
                                r["currency"], r["cadence"], r["status"], overdue))
            due, overdue = advance(due, r["cadence"]), False
    return sorted(out, key=lambda u: (u.due, u.merchant))
