"""Mark money moved between your own accounts so it never counts as spending or income."""

from __future__ import annotations

import sqlite3
import uuid

from fintrack.config import AccountConfig
from fintrack.db import TRANSFER_CATEGORY, category_id
from fintrack.ingest.normalize import merchant_key

PAIR_WINDOW_DAYS = 3


def detect_transfers(conn: sqlite3.Connection, accounts: dict[str, AccountConfig]) -> int:
    """1) Pair a debit in one account with an equal, same-currency credit in another within 3 days.
    2) Mark one-sided transfers (e.g. INR -> EUR remittance) by per-account keywords.
    Your choices are never overridden: rows you categorized by hand, and rows from a merchant you told it
    to remember under a non-transfer category, are left alone. Returns rows marked."""
    transfer_cat = category_id(conn, TRANSFER_CATEGORY)
    yours = _protected_ids(conn)
    marked = 0
    with conn:
        debits = conn.execute(
            """SELECT id, account_id, posted_date, amount_minor, currency FROM transactions
               WHERE is_transfer = 0 AND user_edited = 0 AND amount_minor < 0
               ORDER BY posted_date, id"""
        ).fetchall()
        for d in debits:
            if d["id"] in yours:
                continue
            still_open = conn.execute("SELECT is_transfer FROM transactions WHERE id = ?", (d["id"],)).fetchone()
            if still_open["is_transfer"]:
                continue
            credit = next((c for c in conn.execute(
                """SELECT id FROM transactions
                   WHERE is_transfer = 0 AND user_edited = 0 AND account_id != ? AND currency = ?
                     AND amount_minor = ? AND abs(julianday(posted_date) - julianday(?)) <= ?
                   ORDER BY abs(julianday(posted_date) - julianday(?)), id""",
                (d["account_id"], d["currency"], -d["amount_minor"], d["posted_date"], PAIR_WINDOW_DAYS,
                 d["posted_date"]),
            ).fetchall() if c["id"] not in yours), None)
            if credit:
                group = uuid.uuid4().hex[:12]
                conn.execute(
                    """UPDATE transactions SET is_transfer = 1, transfer_group = ?, category_id = ?,
                       category_source = 'rule' WHERE id IN (?, ?)""",
                    (group, transfer_cat, d["id"], credit["id"]),
                )
                marked += 2

        key_to_id = {r["key"]: r["id"] for r in conn.execute("SELECT id, key FROM accounts")}
        for key, cfg in accounts.items():
            if not cfg.transfer_keywords or key not in key_to_id:
                continue
            rows = conn.execute(
                "SELECT id, description_raw FROM transactions WHERE account_id = ? AND is_transfer = 0 AND user_edited = 0",
                (key_to_id[key],),
            ).fetchall()
            for r in rows:
                if r["id"] in yours:
                    continue
                desc = r["description_raw"].upper()
                if any(kw in desc for kw in cfg.transfer_keywords):
                    conn.execute(
                        "UPDATE transactions SET is_transfer = 1, category_id = ?, category_source = 'rule' WHERE id = ?",
                        (transfer_cat, r["id"]),
                    )
                    marked += 1
    return marked


def _protected_ids(conn: sqlite3.Connection) -> set[int]:
    """Rows whose category comes from you: a remembered merchant (non-transfer category) or a correction."""
    remembered = {r["merchant"] for r in conn.execute(
        """SELECT o.merchant FROM merchant_overrides o JOIN categories c ON c.id = o.category_id
           WHERE c.kind != 'transfer'""")}
    return {r["id"] for r in conn.execute(
        "SELECT id, merchant, category_source FROM transactions WHERE is_transfer = 0 AND user_edited = 0")
        if r["category_source"] == "user" or merchant_key(r["merchant"]) in remembered}
