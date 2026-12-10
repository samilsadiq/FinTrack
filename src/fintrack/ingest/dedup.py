"""Stable per-source keys so re-importing the same data never creates duplicate rows.

* If the source gives a transaction id, the key is that id.
* Otherwise the key hashes (account, date, amount, normalized description, n) where n
  counts identical rows within the batch, so two identical coffees on the same day stay
  two rows, and re-importing the same file reproduces the same keys.
"""

from __future__ import annotations

import hashlib
from collections import Counter

from fintrack.ingest.models import ParsedTxn
from fintrack.ingest.normalize import normalize_description


def id_key(source: str, account_key: str, external_id: str) -> str:
    return f"{source}:{account_key}:id:{external_id}"


def hash_key(source: str, account_key: str, txn: ParsedTxn, occurrence: int) -> str:
    raw = "|".join(
        [
            account_key,
            txn.posted_date.isoformat(),
            str(txn.amount_minor),
            normalize_description(txn.description),
            str(occurrence),
        ]
    )
    return f"{source}:{account_key}:h:{hashlib.sha256(raw.encode()).hexdigest()[:24]}"


def assign_keys(source: str, account_key: str, txns: list[ParsedTxn]) -> list[str]:
    seen: Counter[tuple] = Counter()
    keys: list[str] = []
    for t in txns:
        if t.external_id:
            keys.append(id_key(source, account_key, t.external_id))
            continue
        ident = (t.posted_date, t.amount_minor, normalize_description(t.description))
        keys.append(hash_key(source, account_key, t, seen[ident]))
        seen[ident] += 1
    return keys
