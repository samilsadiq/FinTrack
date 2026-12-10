"""Parse statement exports: ICICI (.xls/.xlsx/.csv), Revolut (.csv), Société Générale (.csv).

Each parser locates its header row by column names instead of fixed positions, because
banks prepend account-info lines that change between downloads.
"""

from __future__ import annotations

import csv
import io
from collections import Counter
from pathlib import Path

from fintrack.ingest.amounts import parse_date, parse_decimal, to_minor
from fintrack.ingest.models import ParsedTxn, ParseResult

DMY_FORMATS = ("%d/%m/%Y", "%d-%m-%Y", "%d/%m/%y", "%d-%m-%y", "%d-%b-%Y", "%d-%b-%y", "%d %b %Y", "%Y-%m-%d")
REVOLUT_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d")


# ---------- file reading ----------

def read_rows(path: Path) -> list[list]:
    suffix = path.suffix.lower()
    if suffix in {".csv", ".txt"}:
        return _read_csv(path)
    if suffix == ".xlsx":
        return _read_xlsx(path)
    if suffix == ".xls":
        return _read_xls(path)
    raise ValueError(f"Unsupported statement file type: {path.name}")


def _read_csv(path: Path) -> list[list]:
    data = path.read_bytes()
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            text = data.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    # Pick the delimiter that yields the widest consistent table. csv.Sniffer guesses ',' for
    # French exports because amounts like "2 350,41" contain commas.
    best_rows, best_score = None, -1
    for delimiter in (",", ";", "\t"):
        rows = list(csv.reader(io.StringIO(text), delimiter=delimiter))
        widths = Counter(len(r) for r in rows if len(r) > 1)
        if not widths:
            continue
        width, n = max(widths.items(), key=lambda kv: (kv[1] * kv[0], kv[0]))
        if n * width > best_score:
            best_rows, best_score = rows, n * width
    return best_rows if best_rows is not None else list(csv.reader(io.StringIO(text)))


def _read_xlsx(path: Path) -> list[list]:
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        return [list(r) for r in wb.worksheets[0].iter_rows(values_only=True)]
    finally:
        wb.close()


def _read_xls(path: Path) -> list[list]:
    if path.read_bytes()[:64].lstrip().startswith(b"<"):
        raise ValueError(
            f"{path.name} is an HTML page saved as .xls. Open it and save as .xlsx or .csv, then re-import."
        )
    import xlrd

    book = xlrd.open_workbook(str(path))
    sheet = book.sheet_by_index(0)
    rows = []
    for r in range(sheet.nrows):
        row = []
        for c in range(sheet.ncols):
            cell = sheet.cell(r, c)
            if cell.ctype == xlrd.XL_CELL_DATE:
                row.append(xlrd.xldate.xldate_as_datetime(cell.value, book.datemode))
            else:
                row.append(cell.value)
        rows.append(row)
    return rows


# ---------- helpers ----------

def _s(value) -> str:
    return "" if value is None else " ".join(str(value).split())


def _find_header(rows: list[list], groups: list[tuple[str, ...]]) -> int | None:
    """Index of the first row where every group has at least one cell containing one of its words."""
    for i, row in enumerate(rows[:200]):
        cells = [_s(c).lower() for c in row]
        if all(any(any(word in cell for word in group) for cell in cells) for group in groups):
            return i
    return None


def _col(header: list, *names: str) -> int | None:
    cells = [_s(c).lower() for c in header]
    for name in names:  # exact match wins over substring match
        if name in cells:
            return cells.index(name)
    for name in names:
        for i, cell in enumerate(cells):
            if name in cell:
                return i
    return None


def _cell(row: list, idx: int | None):
    return row[idx] if idx is not None and idx < len(row) else None


def _latest_row_balance(entries: list[tuple], ascending: bool) -> tuple | None:
    """entries: (date, balance_minor) in file order. Balance at the latest date."""
    with_bal = [e for e in entries if e[1] is not None]
    if not with_bal:
        return None
    last_date = max(e[0] for e in with_bal)
    same_day = [e for e in with_bal if e[0] == last_date]
    return same_day[-1] if ascending else same_day[0]


# ---------- parsers ----------

def parse_icici(rows: list[list], currency: str = "INR") -> ParseResult:
    result = ParseResult()
    hdr = _find_header(rows, [("remarks", "narration", "particulars"), ("withdrawal", "debit"), ("deposit", "credit")])
    if hdr is None:
        raise ValueError("ICICI statement: header row with Remarks / Withdrawal / Deposit columns not found")
    h = rows[hdr]
    c_date = _col(h, "transaction date", "txn date", "value date", "date")
    c_desc = _col(h, "transaction remarks", "remarks", "narration", "particulars")
    c_wd = _col(h, "withdrawal amount (inr )", "withdrawal amount", "withdrawal", "debit")
    c_dep = _col(h, "deposit amount (inr )", "deposit amount", "deposit", "credit")
    c_bal = _col(h, "balance (inr )", "balance")
    balances = []
    for row in rows[hdr + 1:]:
        posted = parse_date(_cell(row, c_date), DMY_FORMATS)
        if posted is None:
            continue  # footer / blank / legend lines
        wd = parse_decimal(_cell(row, c_wd)) or 0
        dep = parse_decimal(_cell(row, c_dep)) or 0
        if wd == 0 and dep == 0:
            result.skipped.append(f"{posted}: zero-amount row")
            continue
        bal = parse_decimal(_cell(row, c_bal))
        bal_minor = to_minor(bal, currency) if bal is not None else None
        result.transactions.append(
            ParsedTxn(posted, to_minor(dep - abs(wd), currency), currency, _s(_cell(row, c_desc)) or "ICICI transaction",
                      balance_after_minor=bal_minor)
        )
        balances.append((posted, bal_minor))
    _attach_balance(result, balances)
    return result


def parse_revolut(rows: list[list], currency: str = "EUR") -> ParseResult:
    result = ParseResult()
    hdr = _find_header(rows, [("completed date", "started date"), ("amount",), ("state",)])
    if hdr is None:
        raise ValueError("Revolut CSV: header row with Completed Date / Amount / State not found")
    h = rows[hdr]
    c_date = _col(h, "completed date", "started date")
    c_desc = _col(h, "description")
    c_amt = _col(h, "amount")
    c_fee = _col(h, "fee")
    c_cur = _col(h, "currency")
    c_state = _col(h, "state")
    c_bal = _col(h, "balance")
    balances = []
    for row in rows[hdr + 1:]:
        if not any(_s(c) for c in row):
            continue
        state = _s(_cell(row, c_state)).upper()
        if state != "COMPLETED":
            result.skipped.append(f"{_s(_cell(row, c_desc))}: state {state or 'blank'}")
            continue
        row_cur = _s(_cell(row, c_cur)).upper() or currency
        if row_cur != currency:
            result.skipped.append(f"{_s(_cell(row, c_desc))}: {row_cur} pocket, account is {currency}")
            continue
        posted = parse_date(_cell(row, c_date), REVOLUT_FORMATS)
        amount = parse_decimal(_cell(row, c_amt))
        if posted is None or amount is None:
            result.skipped.append(f"unparseable row: {row}")
            continue
        fee = parse_decimal(_cell(row, c_fee)) or 0
        bal = parse_decimal(_cell(row, c_bal))
        bal_minor = to_minor(bal, currency) if bal is not None else None
        result.transactions.append(
            ParsedTxn(posted, to_minor(amount - abs(fee), currency), currency,
                      _s(_cell(row, c_desc)) or "Revolut transaction", balance_after_minor=bal_minor)
        )
        balances.append((posted, bal_minor))
    _attach_balance(result, balances)
    return result


def parse_societe_generale(rows: list[list], currency: str = "EUR") -> ParseResult:
    result = ParseResult()
    hdr = _find_header(rows, [("date",), ("libell",), ("montant", "débit", "debit")])
    if hdr is None:
        raise ValueError("Société Générale CSV: header row with Date / Libellé / Montant not found")
    h = rows[hdr]
    c_date = _col(h, "date de l'opération", "date de l'operation", "date")
    c_label = _col(h, "libellé", "libelle")
    c_detail = _col(h, "détail de l'écriture", "detail de l'ecriture")
    c_amt = _col(h, "montant de l'opération", "montant de l'operation", "montant")
    c_debit = _col(h, "débit", "debit")
    c_credit = _col(h, "crédit", "credit")
    c_cur = _col(h, "devise")
    for row in rows[hdr + 1:]:
        posted = parse_date(_cell(row, c_date), DMY_FORMATS)
        if posted is None:
            continue
        row_cur = _s(_cell(row, c_cur)).upper() or currency
        if row_cur != currency:
            result.skipped.append(f"{posted}: currency {row_cur}")
            continue
        if c_amt is not None:
            amount = parse_decimal(_cell(row, c_amt), decimal_comma=True)
        else:
            debit = parse_decimal(_cell(row, c_debit), decimal_comma=True) or 0
            credit = parse_decimal(_cell(row, c_credit), decimal_comma=True) or 0
            amount = credit - abs(debit)
        if not amount:
            result.skipped.append(f"{posted}: no amount")
            continue
        label = _s(_cell(row, c_label))
        detail = _s(_cell(row, c_detail))
        if not detail:
            description = label
        elif detail.upper().startswith(label.upper()):
            description = detail  # detail already repeats the label, with more info
        else:
            description = f"{label} {detail}".strip()
        result.transactions.append(ParsedTxn(posted, to_minor(amount, currency), currency, description or "SG transaction"))
    return result


def _attach_balance(result: ParseResult, balances: list[tuple]) -> None:
    if not result.transactions:
        return
    ascending = result.transactions[0].posted_date <= result.transactions[-1].posted_date
    latest = _latest_row_balance(balances, ascending)
    if latest:
        result.balances.append(latest)


PARSERS = {"icici": parse_icici, "revolut": parse_revolut, "societe_generale": parse_societe_generale}


def parse_statement(path: Path, statement_format: str, currency: str) -> ParseResult:
    if statement_format == "none":
        raise ValueError("This account has statement_format = \"none\" (bank sync only), so statement files "
                         "can't be imported for it. Use .json from Enable Banking, or set a supported format.")
    if path.suffix.lower() == ".pdf":
        if statement_format != "icici":
            raise ValueError(f"PDF statements are only supported for ICICI, not {statement_format}")
        from fintrack.ingest.icici_pdf import parse_pdf

        return parse_pdf(path, currency=currency)
    return PARSERS[statement_format](read_rows(path), currency)
