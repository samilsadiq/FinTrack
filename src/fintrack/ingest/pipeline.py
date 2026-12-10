"""Write parsed transactions to the database with dedup and cross-source reconciliation."""

from __future__ import annotations

import sqlite3
from datetime import date

from fintrack.ingest.dedup import assign_keys
from fintrack.ingest.models import IngestStats, ParsedTxn
from fintrack.ingest.normalize import extract_merchant

SOURCES = ("enable_banking", "statement")
RECONCILE_DAYS = 1

_MATCH_SQL = """
SELECT t.id, t.source FROM transactions t
WHERE t.account_id = :account_id
  AND t.amount_minor = :amount
  AND t.currency = :currency
  AND t.source != :source
  AND abs(julianday(t.posted_date) - julianday(:posted)) <= :days
  AND NOT EXISTS (
      SELECT 1 FROM transaction_keys k WHERE k.transaction_id = t.id AND k.source = :source
  )
ORDER BY abs(julianday(t.posted_date) - julianday(:posted)), t.id
LIMIT 1
"""


def merchant_for(txn: ParsedTxn) -> str:
    if txn.merchant_hint:
        return extract_merchant(txn.merchant_hint)
    return extract_merchant(txn.description)


def ingest(
    conn: sqlite3.Connection,
    account_id: int,
    account_key: str,
    source: str,
    txns: list[ParsedTxn],
) -> IngestStats:
    """Insert new transactions; skip ones already seen; link ones another source already recorded.

    Reconciliation: a row from source S matches an existing row from a *different* source on
    the same account with the same amount, within ±1 day, that S hasn't already claimed.
    The existing row is kept and marked reconciled.
    """
    if source not in SOURCES:
        raise ValueError(f"Unknown source {source}")
    stats = IngestStats()
    keys = assign_keys(source, account_key, txns)
    with conn:
        for txn, key in zip(txns, keys):
            if conn.execute("SELECT 1 FROM transaction_keys WHERE key = ?", (key,)).fetchone():
                stats.duplicate += 1
                continue
            match = conn.execute(
                _MATCH_SQL,
                {
                    "account_id": account_id,
                    "amount": txn.amount_minor,
                    "currency": txn.currency,
                    "source": source,
                    "posted": txn.posted_date.isoformat(),
                    "days": RECONCILE_DAYS,
                },
            ).fetchone()
            if match:
                txn_id = match["id"]
                conn.execute(
                    """UPDATE transactions
                       SET reconciled = 1, needs_review = 0,
                           balance_after_minor = COALESCE(balance_after_minor, ?)
                       WHERE id = ?""",
                    (txn.balance_after_minor, txn_id),
                )
                stats.reconciled += 1
            else:
                cur = conn.execute(
                    """INSERT INTO transactions
                       (account_id, posted_date, amount_minor, currency, description_raw,
                        merchant, balance_after_minor, source)
                       VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        account_id,
                        txn.posted_date.isoformat(),
                        txn.amount_minor,
                        txn.currency,
                        txn.description,
                        merchant_for(txn),
                        txn.balance_after_minor,
                        source,
                    ),
                )
                txn_id = cur.lastrowid
                stats.new += 1
            conn.execute(
                "INSERT INTO transaction_keys (key, transaction_id, source) VALUES (?, ?, ?)",
                (key, txn_id, source),
            )
    return stats


def flag_unconfirmed(
    conn: sqlite3.Connection, account_id: int, confirming_source: str, other_source: str,
    date_from: date, date_to: date,
) -> int:
    """After a statement import, flag rows from `other_source` in the statement's date range
    that the statement did not confirm (e.g. an alert email for a payment that later failed)."""
    with conn:
        cur = conn.execute(
            """UPDATE transactions SET needs_review = 1
               WHERE account_id = ? AND source = ? AND posted_date BETWEEN ? AND ?
                 AND NOT EXISTS (SELECT 1 FROM transaction_keys k
                                 WHERE k.transaction_id = transactions.id AND k.source = ?)""",
            (account_id, other_source, date_from.isoformat(), date_to.isoformat(), confirming_source),
        )
    return cur.rowcount
