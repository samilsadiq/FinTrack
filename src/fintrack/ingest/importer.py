"""Import one file for one account. Type is chosen by extension:
.csv/.xls/.xlsx/.pdf -> statement, .json -> Enable Banking transactions payload."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from fintrack.config import AccountConfig
from fintrack.db import record_balance
from fintrack.ingest import enable_banking, statements
from fintrack.ingest.models import IngestStats, ParseResult
from fintrack.ingest.pipeline import ingest

STATEMENT_SUFFIXES = {".csv", ".txt", ".xls", ".xlsx", ".pdf"}


def account_id_for(conn: sqlite3.Connection, key: str) -> int:
    row = conn.execute("SELECT id FROM accounts WHERE key = ?", (key,)).fetchone()
    if row is None:
        raise KeyError(f"Unknown account '{key}'. Run `fintrack init` after editing accounts.toml.")
    return row["id"]


def import_file(conn: sqlite3.Connection, account: AccountConfig, path: Path) -> tuple[IngestStats, list[str]]:
    account_id = account_id_for(conn, account.key)
    suffix = path.suffix.lower()

    if suffix in STATEMENT_SUFFIXES:
        parsed = statements.parse_statement(path, account.statement_format, account.currency)
        stats = ingest(conn, account_id, account.key, "statement", parsed.transactions)
        _store_balance(conn, account_id, parsed, "statement")

    elif suffix == ".json":
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
        items = payload.get("transactions", []) if isinstance(payload, dict) else payload
        parsed = enable_banking.parse_transactions(items, account.currency)
        stats = ingest(conn, account_id, account.key, "enable_banking", parsed.transactions)
        if isinstance(payload, dict) and payload.get("balances"):
            bal = enable_banking.pick_balance(payload["balances"], account.currency)
            if bal:
                parsed.balances.append(bal)
        _store_balance(conn, account_id, parsed, "enable_banking")

    else:
        raise ValueError(f"Don't know how to import {path.name}")

    stats.skipped += len(parsed.skipped)
    return stats, parsed.skipped


def _store_balance(conn: sqlite3.Connection, account_id: int, parsed: ParseResult, source: str) -> None:
    latest = parsed.latest_balance()
    if latest:
        with conn:
            record_balance(conn, account_id, latest[0].isoformat(), latest[1], source)
