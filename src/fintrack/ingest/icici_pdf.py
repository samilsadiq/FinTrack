"""ICICI savings-account e-statement PDFs (password-protected).

Layout: each transaction spans several text lines. The line with the date carries the amount and the
running balance; the payee name and UPI reference sit on lines above it, reference fragments below.
So:
  * amount (and its sign) = change in running balance, starting from the B/F (brought forward) line;
  * every other line belongs to the date line nearest to it (ties go to the later one, because a
    block's payee name sits above its date line);
  * each page's "Total: deposits withdrawals balance" line is checked; a statement that doesn't add
    up raises instead of importing wrong numbers.

The password comes from the macOS Keychain (service "fintrack-icici-statement", account "icici"),
or ICICI_STATEMENT_PASSWORD in .env.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from fintrack.ingest.amounts import parse_decimal, to_minor
from fintrack.ingest.models import ParsedTxn, ParseResult

KEYCHAIN_SERVICE = "fintrack-icici-statement"
HEADER = re.compile(r"^DATE\s+MODE\s+PARTICULARS\s+DEPOSITS\s+WITHDRAWALS\s+BALANCE", re.I)
TOTAL = re.compile(r"^Total:\s*([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s*$", re.I)
BF = re.compile(r"^(\d{2}-\d{2}-\d{4})\s*B/F\s+([\d,]+\.\d{2})\s*$")
TXN = re.compile(r"^(\d{2}-\d{2}-\d{4})\s*(.*?)\s*([\d,]+\.\d{2})\s+([\d,]+\.\d{2})\s*$")
PAGE_FOOTER = re.compile(r"^Page \d+ of \d+", re.I)
# MODE column text that precedes the particulars on a date line
MODE = re.compile(r"^(CMS TRANSACTION|MOBILE BANKING|NET BANKING|INTERNET BANKING|ATM|BRANCH|CASH|CHEQUE|CLEARING)\s+", re.I)


class StatementError(ValueError):
    pass


def get_password() -> str:
    try:
        out = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE, "-a", "icici", "-w"],
                             capture_output=True, text=True, timeout=10)
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except (FileNotFoundError, subprocess.TimeoutExpired):
        pass
    if os.environ.get("ICICI_STATEMENT_PASSWORD"):
        return os.environ["ICICI_STATEMENT_PASSWORD"]
    if sys.platform == "darwin":
        hint = f"Store it with: security add-generic-password -s {KEYCHAIN_SERVICE} -a icici -w"
    else:
        hint = "Set ICICI_STATEMENT_PASSWORD in .env"
    raise StatementError(f"No ICICI statement password. {hint}")


def table_lines(pages: list[str]) -> tuple[list[str], list[tuple[int, int]]]:
    """Transaction-table lines from every page, plus each page's (deposits, withdrawals) Total."""
    lines, totals = [], []
    for text in pages:
        inside = False
        for line in (text or "").splitlines():
            line = " ".join(line.split())
            if HEADER.match(line):
                inside = True
                continue
            if not inside:
                continue
            m = TOTAL.match(line)
            if m:
                totals.append((to_minor(parse_decimal(m.group(1)), "INR"), to_minor(parse_decimal(m.group(2)), "INR")))
                inside = False
                continue
            if PAGE_FOOTER.match(line):
                inside = False
                continue
            if line:
                lines.append(line)
    return lines, totals


BLOCK_START = re.compile(r"^(UPI|NEFT|IMPS|MMT|RTGS|BIL|INF|ACH|CMS|NFS|VAT|MAT|VPS|IPS|EBA|TOP|BBPS|NACH)[/\-]", re.I)


def group_lines(lines: list[str], date_rows: set[int]) -> dict[int, list[tuple[int, str]]]:
    """Assign each non-date line to a transaction, reading top to bottom:
    a payment-reference line (UPI/..., ACH/..., NEFT-...) or a payee name directly above one opens the
    NEXT transaction; any other line continues the CURRENT one (wrapped reference fragments)."""
    extra: dict[int, list[tuple[int, str]]] = {i: [] for i in date_rows}
    pending: list[tuple[int, str]] = []
    current: int | None = None
    for i, line in enumerate(lines):
        if i in date_rows:
            extra[i].extend(pending)
            pending, current = [], i
            continue
        if BF.match(line):
            continue
        nxt = lines[i + 1] if i + 1 < len(lines) else ""
        opens_next = bool(BLOCK_START.match(line)) or (bool(BLOCK_START.match(nxt)) and "/" not in line)
        if opens_next or pending or current is None:
            pending.append((i, line))
        else:
            extra[current].append((i, line))
    if pending and current is not None:   # trailing lines after the last date line
        extra[current].extend(pending)
    return extra


@dataclass
class _Row:
    index: int
    posted: datetime
    particulars: str
    balance: int


def parse_lines(lines: list[str], totals: list[tuple[int, int]] | None = None, currency: str = "INR") -> ParseResult:
    result = ParseResult()
    opening = None
    rows: list[_Row] = []
    for i, line in enumerate(lines):
        m = BF.match(line)
        if m:
            opening = to_minor(parse_decimal(m.group(2)), currency)
            continue
        m = TXN.match(line)
        if m:
            rows.append(_Row(i, datetime.strptime(m.group(1), "%d-%m-%Y"), MODE.sub("", m.group(2).strip()),
                             to_minor(parse_decimal(m.group(4)), currency)))
    if not rows:
        return result
    if opening is None:
        raise StatementError("No B/F (opening balance) line found; can't tell deposits from withdrawals.")

    extra = group_lines(lines, {r.index for r in rows})

    prev = opening
    deposits = withdrawals = 0
    for r in rows:
        amount = r.balance - prev
        prev = r.balance
        if amount == 0:
            result.skipped.append(f"{r.posted:%Y-%m-%d}: zero-amount row")
            continue
        around = [text for _, text in sorted(extra[r.index])]
        before = [text for i, text in sorted(extra[r.index]) if i < r.index]
        parts = before + ([r.particulars] if r.particulars else []) + [t for t in around if t not in before]
        description = " ".join(parts) or "ICICI transaction"
        # A plain payee name (no slashes) right above the UPI line is the cleanest merchant name
        hint = before[0] if before and "/" not in before[0] and len(before) >= 2 else None
        result.transactions.append(ParsedTxn(r.posted.date(), amount, currency, description,
                                             balance_after_minor=r.balance, merchant_hint=hint))
        if amount > 0:
            deposits += amount
        else:
            withdrawals -= amount
    if totals:
        want_dep, want_wd = sum(t[0] for t in totals), sum(t[1] for t in totals)
        if (deposits, withdrawals) != (want_dep, want_wd):
            raise StatementError(
                f"Statement doesn't add up: parsed deposits {deposits / 100:,.2f} / withdrawals {withdrawals / 100:,.2f}, "
                f"statement says {want_dep / 100:,.2f} / {want_wd / 100:,.2f}. Not imported."
            )
    last = rows[-1]
    result.balances.append((last.posted.date(), last.balance))
    return result


def parse_pdf(path: Path, password: str | None = None, currency: str = "INR") -> ParseResult:
    import pdfplumber

    try:
        with pdfplumber.open(path, password=password if password is not None else get_password()) as pdf:
            pages = [page.extract_text() or "" for page in pdf.pages]
    except StatementError:
        raise
    except Exception as e:  # noqa: BLE001 — pdfminer raises generic errors for a wrong password
        raise StatementError(f"Could not open {path.name} (wrong password or not a PDF): {type(e).__name__}") from e
    lines, totals = table_lines(pages)
    return parse_lines(lines, totals, currency)
