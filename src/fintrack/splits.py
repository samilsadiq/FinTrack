"""Your share of a payment split with others.

Pay €800 for a shared Airbnb, set your share to €200: €200 counts as Travel spending; the other €600
is money friends owe you and is left out of spending and income. Tag their repayments
"Settled with friends" so those are left out too. Balances always use the full amount.

Reports use the counted amount: coalesce(share_minor, amount_minor).
"""

from __future__ import annotations

import sqlite3

COUNTED = "coalesce(t.share_minor, t.amount_minor)"


def split_evenly(amount_minor: int, people: int) -> int:
    """Your share when `people` (including you) split it equally."""
    if people < 1:
        raise ValueError("people must be at least 1")
    return round(amount_minor / people)


def set_share(conn: sqlite3.Connection, txn_id: int, share_minor: int | None) -> None:
    """Set your part of a transaction (None = all of it). The sign follows the transaction, so 200 or -200
    on an -800 payment both mean €200 of it is yours."""
    row = conn.execute("SELECT amount_minor FROM transactions WHERE id = ?", (txn_id,)).fetchone()
    if row is None:
        raise KeyError(f"No transaction with id {txn_id}")
    amount = row["amount_minor"]
    if share_minor is not None:
        share_minor = abs(share_minor) * (1 if amount >= 0 else -1)
        if abs(share_minor) > abs(amount):
            raise ValueError("Your share can't be more than the payment itself.")
        if share_minor == amount:
            share_minor = None  # all of it
    with conn:
        conn.execute("UPDATE transactions SET share_minor = ? WHERE id = ?", (share_minor, txn_id))
