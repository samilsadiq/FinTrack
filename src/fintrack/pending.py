"""Pending (not yet booked) bank transactions, kept in data/pending.json.

Banks often include a pending payment in the balance before they book it. Pending rows can change id or
amount when they book, so they never go into the transactions table. Each sync replaces an account's
pending list with what the bank reports now; once a payment books it drops off here and appears as a
normal transaction.
"""

from __future__ import annotations

import json
import os
from datetime import datetime

from fintrack.config import Settings
from fintrack.ingest.models import ParsedTxn
from fintrack.ingest.pipeline import merchant_for


def _path(settings: Settings):
    return settings.data_dir / "pending.json"


def load(settings: Settings) -> dict[str, list[dict]]:
    """{account key: [{date, amount_minor, currency, merchant, description}]}"""
    try:
        return json.loads(_path(settings).read_text(encoding="utf-8")).get("accounts", {})
    except (FileNotFoundError, ValueError):
        return {}


def save_account(settings: Settings, account_key: str, txns: list[ParsedTxn]) -> None:
    """Replace one account's pending list (other accounts keep theirs, e.g. if their fetch failed)."""
    accounts = load(settings)
    accounts[account_key] = [
        {"date": t.posted_date.isoformat(), "amount_minor": t.amount_minor, "currency": t.currency,
         "merchant": merchant_for(t) or "", "description": t.description}
        for t in sorted(txns, key=lambda t: t.posted_date, reverse=True)
    ]
    path = _path(settings)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps({"updated": datetime.now().isoformat(timespec="seconds"), "accounts": accounts},
                              indent=1, ensure_ascii=False), encoding="utf-8")
    os.chmod(tmp, 0o600)  # owner-only on macOS/Linux; no effect on Windows
    tmp.replace(path)
