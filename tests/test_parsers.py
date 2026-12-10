from datetime import date, datetime

from conftest import FIXTURES

from fintrack.ingest import enable_banking, statements
from fintrack.ingest.amounts import parse_decimal, to_minor
from fintrack.ingest.normalize import extract_merchant


def test_amount_parsing():
    assert to_minor(parse_decimal("1,50,000.00"), "INR") == 15_000_000
    assert to_minor(parse_decimal("2 100,00", decimal_comma=True), "EUR") == 210_000
    assert to_minor(parse_decimal("-19,99", decimal_comma=True), "EUR") == -1999
    assert parse_decimal("") is None and parse_decimal("-") is None


def test_icici_csv():
    r = statements.parse_statement(FIXTURES / "icici_statement.csv", "icici", "INR")
    assert len(r.transactions) == 8
    first = r.transactions[0]
    assert first.posted_date == date(2026, 11, 1) and first.amount_minor == 15_000_000
    assert r.transactions[3].amount_minor == -124_050
    assert sum(t.amount_minor for t in r.transactions) == 14_721_050 - 8_000_000  # closing - opening
    assert r.latest_balance() == (date(2026, 11, 22), 14_721_050)


def test_icici_xlsx_matches_csv(tmp_path):
    from openpyxl import Workbook

    csv_rows = statements.read_rows(FIXTURES / "icici_statement.csv")
    wb = Workbook()
    ws = wb.active
    for row in csv_rows:
        out = []
        for cell in row:
            try:
                out.append(datetime.strptime(cell, "%d/%m/%Y"))  # real exports store dates as dates
            except ValueError:
                out.append(cell)
        ws.append(out)
    path = tmp_path / "icici.xlsx"
    wb.save(path)
    from_xlsx = statements.parse_statement(path, "icici", "INR").transactions
    from_csv = statements.parse_statement(FIXTURES / "icici_statement.csv", "icici", "INR").transactions
    assert from_xlsx == from_csv


def test_revolut_csv():
    r = statements.parse_statement(FIXTURES / "revolut.csv", "revolut", "EUR")
    assert len(r.transactions) == 7  # 9 rows - pending - USD pocket
    assert len(r.skipped) == 2
    exchange = next(t for t in r.transactions if t.description == "Exchanged to USD")
    assert exchange.amount_minor == -5025  # amount + fee
    assert r.latest_balance() == (date(2026, 11, 14), 34_870)


def test_societe_generale_csv():
    r = statements.parse_statement(FIXTURES / "societe_generale.csv", "societe_generale", "EUR")
    assert len(r.transactions) == 6
    salary = next(t for t in r.transactions if "SALAIRE" in t.description)
    assert salary.amount_minor == 210_000 and salary.posted_date == date(2026, 11, 1)
    assert sum(t.amount_minor for t in r.transactions) == 210_000 - 20_000 - 85_000 - 3_460 + 24_500 - 1_999


def test_merchant_extraction():
    assert extract_merchant("UPI/432112345678/SWIGGY/swiggy@axisbank/Payment/AXIS BANK") == "Swiggy"
    assert extract_merchant("CARTE X1234 14/11 MONOPRIX PARIS 15") == "Monoprix Paris 15"
    assert extract_merchant("PRLV SEPA FREE MOBILE") == "Free Mobile"


def test_enable_banking_payload():
    import json

    payload = json.loads((FIXTURES / "enable_banking_sg.json").read_text())
    r = enable_banking.parse_transactions(payload["transactions"], "EUR")
    assert len(r.transactions) == 3 and r.skipped == ["pending (PDNG)"]
    free = r.transactions[0]
    assert free.amount_minor == -1999 and free.external_id == "sg-tx-0006"
    assert r.transactions[1].amount_minor == 24_500
    assert enable_banking.pick_balance(payload["balances"], "EUR") == (date(2026, 11, 24), 235_041)


def test_find_aspsp_and_consent_cap():
    banks = [{"name": "Société Générale", "country": "FR", "maximum_consent_validity": 15552000},
             {"name": "Revolut", "country": "FR"}, {"name": "Société Générale Private Banking", "country": "FR"}]
    assert enable_banking.find_aspsp(banks, "societe generale")["name"] == "Société Générale"   # exact beats partial
    assert enable_banking.find_aspsp(banks, "revolut")["name"] == "Revolut"
    assert enable_banking.find_aspsp(banks, "Private") ["name"] == "Société Générale Private Banking"
    assert enable_banking.find_aspsp(banks, "Nonexistent Bank") is None
    assert enable_banking.consent_days(banks[0], 365) == 180 and enable_banking.consent_days(banks[1], 180) == 180


def test_enable_banking_pagination_keeps_date_from():
    import httpx

    seen = []

    def handler(request):
        seen.append(dict(request.url.params))
        if "continuation_key" not in request.url.params:
            return httpx.Response(200, json={"transactions": [{"transaction_id": "a"}], "continuation_key": "k1"})
        return httpx.Response(200, json={"transactions": [{"transaction_id": "b"}], "continuation_key": None})

    client = enable_banking.EnableBankingClient("app", "unused", http=httpx.Client(
        transport=httpx.MockTransport(handler), base_url="https://eb.test"))
    client._headers = lambda: {}
    items = client.transactions("uid", date(2026, 8, 1))
    assert [t["transaction_id"] for t in items] == ["a", "b"]
    assert seen == [{"date_from": "2026-08-01"}, {"date_from": "2026-08-01", "continuation_key": "k1"}]


def test_enable_banking_pending_kept_apart():
    import json

    payload = json.loads((FIXTURES / "enable_banking_sg.json").read_text())
    r = enable_banking.parse_transactions(payload["transactions"], "EUR")
    assert len(r.pending) == 1 and len(r.transactions) == 3      # pending never mixed into booked rows
    salary = enable_banking.parse_transactions([{
        "status": "PDNG", "value_date": "2026-11-27", "credit_debit_indicator": "CRDT",
        "transaction_amount": {"currency": "EUR", "amount": "1234.50"},
        "remittance_information": ["VIREMENT VIR RECU DE: ACME CORP MOTIF: SALAIRE 11 2026"],
    }], "EUR")
    assert salary.transactions == [] and salary.pending[0].amount_minor == 123450
    assert salary.pending[0].posted_date == date(2026, 11, 27)


def test_statement_format_none_is_sync_only(tmp_path):
    import pytest

    from fintrack.config import load_accounts

    cfg = tmp_path / "accounts.toml"
    cfg.write_text('[[account]]\nkey = "bnp"\nname = "BNP"\ninstitution = "BNP Paribas"\ncountry = "FR"\n'
                   'currency = "EUR"\nstatement_format = "none"\nenable_banking_aspsp = "BNP Paribas"\n')
    assert load_accounts(cfg)[0].statement_format == "none"
    with pytest.raises(ValueError, match="bank sync only"):
        statements.parse_statement(FIXTURES / "revolut.csv", "none", "EUR")
