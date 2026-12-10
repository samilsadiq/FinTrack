from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date


@dataclass(frozen=True)
class ParsedTxn:
    posted_date: date
    amount_minor: int          # signed: negative = money out
    currency: str
    description: str
    external_id: str | None = None
    balance_after_minor: int | None = None
    merchant_hint: str | None = None   # payee name when the source gives one directly


@dataclass
class ParseResult:
    transactions: list[ParsedTxn] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)              # human-readable reasons
    balances: list[tuple[date, int]] = field(default_factory=list)  # (as_of, amount_minor)
    pending: list[ParsedTxn] = field(default_factory=list)        # not booked yet: shown, never stored

    def latest_balance(self) -> tuple[date, int] | None:
        return max(self.balances, key=lambda b: b[0]) if self.balances else None


@dataclass
class IngestStats:
    new: int = 0
    duplicate: int = 0
    reconciled: int = 0
    skipped: int = 0

    def __iadd__(self, other: "IngestStats") -> "IngestStats":
        self.new += other.new
        self.duplicate += other.duplicate
        self.reconciled += other.reconciled
        self.skipped += other.skipped
        return self
