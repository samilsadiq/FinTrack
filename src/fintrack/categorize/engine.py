"""Assign categories. Precedence for each transaction:

1. your correction for that merchant (merchant_overrides)  -> category_source = 'user'
2. the first matching rule                                 -> 'rule'
3. the LLM fallback, only if enabled                       -> 'llm'
4. otherwise uncategorized                                 -> 'none'

Rows you edited by hand (user_edited = 1) and detected transfers are never changed here.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass

from fintrack.categorize.rules import first_match, load_rules
from fintrack.ingest.normalize import extract_merchant, merchant_key

log = logging.getLogger("fintrack.categorize")


@dataclass
class CategorizeStats:
    user: int = 0
    rule: int = 0
    llm: int = 0
    none: int = 0
    changed: int = 0


def _kinds(conn: sqlite3.Connection) -> dict[int, str]:
    return {r["id"]: r["kind"] for r in conn.execute("SELECT id, kind FROM categories")}


def _overrides(conn: sqlite3.Connection) -> dict[str, int]:
    return {r["merchant"]: r["category_id"] for r in conn.execute("SELECT merchant, category_id FROM merchant_overrides")}


def refresh_merchants(conn: sqlite3.Connection) -> int:
    """Re-derive merchant names after the extractor improves. Enable Banking rows keep theirs
    (they come from the bank's payee field, not the description)."""
    changed = 0
    with conn:
        for r in conn.execute(
            "SELECT id, description_raw, merchant FROM transactions WHERE source != 'enable_banking'"
        ).fetchall():
            new = extract_merchant(r["description_raw"])
            if new != r["merchant"]:
                conn.execute("UPDATE transactions SET merchant = ? WHERE id = ?", (new, r["id"]))
                changed += 1
    return changed


def categorize(conn: sqlite3.Connection, llm=None) -> CategorizeStats:
    stats = CategorizeStats()
    rules = load_rules(conn)
    overrides = _overrides(conn)
    kinds = _kinds(conn)
    rows = conn.execute(
        """SELECT id, account_id, description_raw, merchant, amount_minor, currency, category_id, category_source
           FROM transactions WHERE user_edited = 0 AND is_transfer = 0"""
    ).fetchall()

    decisions: dict[int, tuple[int | None, str]] = {}
    pending: list[sqlite3.Row] = []
    for r in rows:
        key = merchant_key(r["merchant"])
        if key and key in overrides:
            decisions[r["id"]] = (overrides[key], "user")
            continue
        rule = first_match(rules, description=r["description_raw"], merchant=r["merchant"],
                           amount_minor=r["amount_minor"], account_id=r["account_id"])
        if rule:
            decisions[r["id"]] = (rule.category_id, "rule")
        elif r["category_source"] == "llm" and r["category_id"] is not None:
            decisions[r["id"]] = (r["category_id"], "llm")  # keep; don't pay to ask again
        else:
            pending.append(r)

    if pending and llm is not None:
        decisions.update(_ask_llm(conn, llm, pending))
    for r in pending:
        decisions.setdefault(r["id"], (None, "none"))

    current = {r["id"]: (r["category_id"], r["category_source"]) for r in rows}
    with conn:
        for txn_id, (cat, source) in decisions.items():
            setattr(stats, source, getattr(stats, source) + 1)
            if current[txn_id] == (cat, source):
                continue
            is_transfer = 1 if cat is not None and kinds.get(cat) == "transfer" else 0
            conn.execute(
                "UPDATE transactions SET category_id = ?, category_source = ?, is_transfer = ? WHERE id = ?",
                (cat, source, is_transfer, txn_id),
            )
            stats.changed += 1
    return stats


def _ask_llm(conn: sqlite3.Connection, llm, pending: list[sqlite3.Row]) -> dict[int, tuple[int, str]]:
    """One question per distinct (merchant, money in/out). Reuses earlier LLM answers for the same merchant."""
    from fintrack.categorize.llm import LLMItem

    names = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM categories")}
    remembered = {}
    for r in conn.execute(
        "SELECT merchant, amount_minor, category_id FROM transactions WHERE category_source = 'llm' AND category_id IS NOT NULL"
    ):
        remembered[(merchant_key(r["merchant"]), r["amount_minor"] < 0)] = r["category_id"]

    groups: dict[tuple[str, bool], list[sqlite3.Row]] = {}
    for r in pending:
        key = (merchant_key(r["merchant"]), r["amount_minor"] < 0)
        if key[0]:
            groups.setdefault(key, []).append(r)

    out: dict[int, tuple[int, str]] = {}
    to_ask: list[tuple[tuple[str, bool], LLMItem]] = []
    for key, members in groups.items():
        if key in remembered:
            for m in members:
                out[m["id"]] = (remembered[key], "llm")
        else:
            sample = members[0]
            to_ask.append((key, LLMItem(sample["merchant"], sample["amount_minor"], sample["currency"])))

    if to_ask:
        answers = llm.classify([item for _, item in to_ask], sorted(names))
        for idx, category in answers.items():
            if category not in names:
                continue
            key = to_ask[idx][0]
            for m in groups[key]:
                out[m["id"]] = (names[category], "llm")
        log.info("LLM categorized %d of %d merchants", len(answers), len(to_ask))
    return out


def set_category(conn: sqlite3.Connection, txn_id: int, category: str, remember: bool = True) -> int:
    """Your correction. With remember=True (default) the merchant is remembered, and every other
    transaction from that merchant that you haven't edited individually is updated too.
    Returns the number of transactions changed."""
    cat_row = conn.execute("SELECT id, kind FROM categories WHERE name = ?", (category,)).fetchone()
    if cat_row is None:
        raise KeyError(f"Unknown category: {category}")
    txn = conn.execute("SELECT id, merchant FROM transactions WHERE id = ?", (txn_id,)).fetchone()
    if txn is None:
        raise KeyError(f"No transaction with id {txn_id}")
    is_transfer = 1 if cat_row["kind"] == "transfer" else 0
    changed = 0
    with conn:
        conn.execute(
            """UPDATE transactions SET category_id = ?, category_source = 'user', user_edited = 1, is_transfer = ?,
               transfer_group = CASE WHEN ? = 1 THEN transfer_group ELSE NULL END WHERE id = ?""",
            (cat_row["id"], is_transfer, is_transfer, txn_id),
        )
        changed += 1
        key = merchant_key(txn["merchant"])
        if remember and key:
            conn.execute(
                """INSERT INTO merchant_overrides (merchant, category_id, updated_at) VALUES (?, ?, CURRENT_TIMESTAMP)
                   ON CONFLICT (merchant) DO UPDATE SET category_id = excluded.category_id, updated_at = CURRENT_TIMESTAMP""",
                (key, cat_row["id"]),
            )
            for r in conn.execute(
                "SELECT id, merchant FROM transactions WHERE id != ? AND user_edited = 0 AND transfer_group IS NULL",
                (txn_id,),
            ).fetchall():
                if merchant_key(r["merchant"]) == key:
                    conn.execute(
                        "UPDATE transactions SET category_id = ?, category_source = 'user', is_transfer = ? WHERE id = ?",
                        (cat_row["id"], is_transfer, r["id"]),
                    )
                    changed += 1
    return changed


def forget_merchant(conn: sqlite3.Connection, merchant: str) -> bool:
    """Drop a remembered correction; the next `categorize` run falls back to rules / LLM."""
    key = merchant_key(merchant)
    with conn:
        cur = conn.execute("DELETE FROM merchant_overrides WHERE merchant = ?", (key,))
        for r in conn.execute(
            "SELECT id, merchant FROM transactions WHERE user_edited = 0 AND category_source = 'user'"
        ).fetchall():
            if merchant_key(r["merchant"]) == key:
                conn.execute(
                    "UPDATE transactions SET category_source = 'none', category_id = NULL, is_transfer = 0 WHERE id = ?",
                    (r["id"],),
                )
    return cur.rowcount > 0
