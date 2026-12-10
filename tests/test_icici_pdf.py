"""ICICI e-statement parsing on synthetic text that mimics the PDF layout (no real data)."""

from datetime import date

import pytest

from fintrack.ingest.icici_pdf import StatementError, parse_lines, table_lines
from fintrack.ingest.pipeline import merchant_for

PAGE1 = """Some header text
Statement of Transactions in Savings Account XXXXXXXX1234 in INR for the period
DATE MODE PARTICULARS DEPOSITS WITHDRAWALS BALANCE
01-11-2026 B/F 10,000.00
01-11-2026CMS TRANSACTION CMS/Example Fund/Final Dividend For The Yea 100.00 10,100.00
SAMPLE PERSON NAME
UPI/SAMPLE PER/XXabc@okicici/Paid via C/ICICI
02-11-2026 1,500.00 8,600.00
Bank/600000000001/YCDAAAAAAAAAAAAAAAAAAAAAAAAAAAA
886D4
03-11-2026 ACH/SAMPLE RAIL LTD/1234567 4.00 8,604.00
CORNER
UPI/CORNER/XX1111@ybl/Paid via C/YES BANK
04-11-2026 66.00 8,538.00
L/600000000002/YCDBBBBBBBBBBBBBBBBBBBBBBBBBBBB
3c
Total: 104.00 1,566.00 8,538.00
Page 1 of 3 M-000
"""
PAGE2 = """Statement of Transactions in Savings Account XXXXXXXX1234 in INR for the period
DATE MODE PARTICULARS DEPOSITS WITHDRAWALS BALANCE
Example Store Pvt Ltd
UPI/Example St/XX2222@ptys/Paid via C/AXIS
05-11-2026 2,000.00 10,538.00
BANK/600000000003/ICIffffffffffffffffffffffffffff
Total: 2,000.00 0.00 10,538.00
Sincerely, Team ICICI Bank
Page 2 of 3 M-000
"""


def test_table_lines_keep_only_transaction_rows():
    lines, totals = table_lines([PAGE1, PAGE2, "boilerplate page"])
    assert lines[0].startswith("01-11-2026 B/F") and "Sincerely" not in " ".join(lines)
    assert totals == [(10_400, 156_600), (200_000, 0)]


def test_parse_amounts_signs_and_merchants():
    lines, totals = table_lines([PAGE1, PAGE2])
    r = parse_lines(lines, totals)
    got = [(t.posted_date.day, t.amount_minor, merchant_for(t)) for t in r.transactions]
    assert got == [
        (1, 10_000, "Example Fund"),            # mode text stripped, CMS prefix handled
        (2, -150_000, "Sample Person Name"),    # payee name line above the UPI line
        (3, 400, "Sample Rail"),                # "886D4" fragment stays with the previous row
        (4, -6_600, "Corner"),                  # one-word payee still opens the next row
        (5, 200_000, "Example Store"),          # block continues across the page break
    ]
    assert r.latest_balance() == (date(2026, 11, 5), 1_053_800)
    assert "886D4" in r.transactions[1].description and "886D4" not in r.transactions[2].description


def test_totals_mismatch_refuses_import():
    lines, totals = table_lines([PAGE1, PAGE2])
    with pytest.raises(StatementError, match="doesn't add up"):
        parse_lines(lines, [(10_400, 156_600), (999_900, 0)])


def test_missing_opening_balance_refuses():
    lines, _ = table_lines([PAGE1])
    with pytest.raises(StatementError, match="B/F"):
        parse_lines([l for l in lines if "B/F" not in l])
