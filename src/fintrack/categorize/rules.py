"""Rules: ordered by priority (lower first, then id); the first matching rule wins."""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field

from fintrack.db import category_id

MATCH_TYPES = ("contains", "regex", "exact")
FIELDS = ("description", "merchant")


@dataclass(frozen=True)
class Rule:
    id: int
    priority: int
    field: str
    match_type: str
    pattern: str
    amount_min_minor: int | None
    amount_max_minor: int | None
    account_id: int | None
    category_id: int
    _regex: re.Pattern | None = field(default=None, compare=False, repr=False)


def _norm(text: str | None) -> str:
    return " ".join((text or "").upper().split())


def load_rules(conn: sqlite3.Connection) -> list[Rule]:
    rules = []
    for r in conn.execute("SELECT * FROM rules WHERE active = 1 ORDER BY priority, id"):
        regex = re.compile(r["pattern"], re.I) if r["match_type"] == "regex" else None
        rules.append(Rule(r["id"], r["priority"], r["field"], r["match_type"], r["pattern"],
                          r["amount_min_minor"], r["amount_max_minor"], r["account_id"], r["category_id"], regex))
    return rules


def rule_matches(rule: Rule, *, description: str, merchant: str | None, amount_minor: int, account_id: int) -> bool:
    if rule.account_id is not None and rule.account_id != account_id:
        return False
    if rule.amount_min_minor is not None and amount_minor < rule.amount_min_minor:
        return False
    if rule.amount_max_minor is not None and amount_minor > rule.amount_max_minor:
        return False
    text = description if rule.field == "description" else (merchant or "")
    if rule.match_type == "regex":
        return bool(rule._regex.search(text))
    if rule.match_type == "exact":
        return _norm(text) == _norm(rule.pattern)
    return _norm(rule.pattern) in _norm(text)


def first_match(rules: list[Rule], **txn) -> Rule | None:
    return next((r for r in rules if rule_matches(r, **txn)), None)


def add_rule(
    conn: sqlite3.Connection, pattern: str, category: str, *, match_type: str = "contains",
    field: str = "description", priority: int = 100, amount_min_minor: int | None = None,
    amount_max_minor: int | None = None, account_id: int | None = None,
) -> int:
    if match_type not in MATCH_TYPES:
        raise ValueError(f"match_type must be one of {MATCH_TYPES}")
    if field not in FIELDS:
        raise ValueError(f"field must be one of {FIELDS}")
    if match_type == "regex":
        re.compile(pattern)  # fail early on a bad pattern
    with conn:
        cur = conn.execute(
            """INSERT INTO rules (priority, field, match_type, pattern, amount_min_minor, amount_max_minor,
                                  account_id, category_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
            (priority, field, match_type, pattern, amount_min_minor, amount_max_minor, account_id,
             category_id(conn, category)),
        )
    return cur.lastrowid
