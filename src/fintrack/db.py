"""SQLite connection, schema creation, seed data and account upserts."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fintrack.config import AccountConfig
from fintrack.ingest.amounts import parse_decimal, to_minor

SCHEMA_VERSION = 2
TRANSFER_CATEGORY = "Transfer Between Own Accounts"
SETTLED_CATEGORY = "Settled with friends"

DEFAULT_CATEGORIES: list[tuple[str, str]] = [
    ("Salary", "income"),
    ("Interest & Dividends", "income"),
    ("Refunds & Cashback", "income"),
    ("Other Income", "income"),
    ("Groceries", "expense"),
    ("Dining & Food Delivery", "expense"),
    ("Transport", "expense"),
    ("Travel", "expense"),
    ("Shopping", "expense"),
    ("Bills & Utilities", "expense"),
    ("Rent & Housing", "expense"),
    ("Subscriptions", "expense"),
    ("Health", "expense"),
    ("Entertainment", "expense"),
    ("Education", "expense"),
    ("Personal Care", "expense"),
    ("Insurance", "expense"),
    ("Loan & EMI", "expense"),
    ("Taxes", "expense"),
    ("Fees & Charges", "expense"),
    ("Cash Withdrawal", "expense"),
    ("Gifts & Donations", "expense"),
    ("Other Expense", "expense"),
    ("Investments & Savings", "investment"),
    (TRANSFER_CATEGORY, "transfer"),
    # Money you fronted for friends and their repayments: kept in history and balances,
    # but not counted as your spending or income.
    (SETTLED_CATEGORY, "transfer"),
]


def connect(path: Path | str) -> sqlite3.Connection:
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    if str(path) != ":memory:":
        conn.execute("PRAGMA journal_mode = WAL")
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    fresh = conn.execute("PRAGMA user_version").fetchone()[0] == 0
    conn.executescript(Path(__file__).with_name("schema.sql").read_text(encoding="utf-8"))
    _migrate(conn)
    from fintrack.splitwise import ensure_schema as ensure_splitwise_schema

    ensure_splitwise_schema(conn)
    conn.executemany(
        "INSERT OR IGNORE INTO categories (name, kind) VALUES (?, ?)", DEFAULT_CATEGORIES
    )
    if fresh:  # starter rules only on first creation, so later edits/deletions stick
        from fintrack.categorize.seed_rules import seed_rules

        seed_rules(conn)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    conn.commit()


def _migrate(conn: sqlite3.Connection) -> None:
    """Bring an older database up to the current schema (additive changes only)."""
    columns = {r[1] for r in conn.execute("PRAGMA table_info(transactions)")}
    if "share_minor" not in columns:  # v2: your share of a split payment
        conn.execute("ALTER TABLE transactions ADD COLUMN share_minor INTEGER")


def category_id(conn: sqlite3.Connection, name: str) -> int:
    row = conn.execute("SELECT id FROM categories WHERE name = ?", (name,)).fetchone()
    if row is None:
        raise KeyError(f"Unknown category: {name}")
    return row["id"]


def upsert_accounts(conn: sqlite3.Connection, accounts: list[AccountConfig]) -> dict[str, int]:
    """Insert or update accounts from config. Never touches external_id (set by `eb-link`)."""
    ids: dict[str, int] = {}
    with conn:
        for a in accounts:
            opening = to_minor(parse_decimal(a.opening_balance) or 0, a.currency)
            conn.execute(
                """
                INSERT INTO accounts (key, name, institution, country, currency, opening_balance_minor)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT (key) DO UPDATE SET
                    name = excluded.name, institution = excluded.institution,
                    country = excluded.country, currency = excluded.currency,
                    opening_balance_minor = excluded.opening_balance_minor
                """,
                (a.key, a.name, a.institution, a.country, a.currency, opening),
            )
            ids[a.key] = conn.execute("SELECT id FROM accounts WHERE key = ?", (a.key,)).fetchone()["id"]
    return ids


def record_balance(conn: sqlite3.Connection, account_id: int, as_of: str, amount_minor: int, source: str) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO account_balances (account_id, as_of, amount_minor, source) VALUES (?, ?, ?, ?)",
        (account_id, as_of, amount_minor, source),
    )
