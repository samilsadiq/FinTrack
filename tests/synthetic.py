"""Four months (Aug–Nov 2026) of synthetic history for the three accounts. No real data.

Known totals for November 2026 (used by the tests):
  INR  income 150,000.00   expenses 31,339.75   (EMI 25,000 + Netflix 649 + Zepto 4,620.75 + Swiggy 1,070)
  EUR  income   2,100.00   expenses    939.18   (Spotify 11.99 + Uber 22.20 + Carrefour 35.00 + rent 850 + Free 19.99)
Transfers (ICICI -> Revolut remittance, SG -> Revolut top-up) are excluded from both.
"""

from __future__ import annotations

from datetime import date

from fintrack.categorize.engine import categorize
from fintrack.cashflow.recurring import detect_recurring
from fintrack.db import record_balance
from fintrack.ingest.amounts import parse_decimal, to_minor
from fintrack.ingest.models import ParsedTxn
from fintrack.ingest.pipeline import ingest
from fintrack.ingest.transfers import detect_transfers

TODAY = date(2026, 11, 25)
MONTHS = [(2026, 8, "AUG"), (2026, 9, "SEP"), (2026, 10, "OCT"), (2026, 11, "NOV")]
ZEPTO = [("3", "1240.50"), ("10", "860.00"), ("17", "1530.25"), ("24", "990.00")]
CARREFOUR = ["23.45", "41.10", "18.70", "35.00"]

ICICI_OPENING = "80000.00"
REVOLUT_OPENING = "250.00"
SG_SNAPSHOT = (date(2026, 10, 31), "1500.00")   # bank-reported balance at end of October


def _t(y, m, d, amount, cur, desc):
    return ParsedTxn(date(y, m, int(d)), to_minor(parse_decimal(amount), cur), cur, desc)


def build_history(conn, accounts) -> None:
    ids = {r["key"]: r["id"] for r in conn.execute("SELECT id, key FROM accounts")}
    with conn:
        conn.execute("UPDATE accounts SET opening_balance_minor = ? WHERE key = 'icici'", (to_minor(parse_decimal(ICICI_OPENING), "INR"),))
        conn.execute("UPDATE accounts SET opening_balance_minor = ? WHERE key = 'revolut'", (to_minor(parse_decimal(REVOLUT_OPENING), "EUR"),))
        record_balance(conn, ids["sg"], SG_SNAPSHOT[0].isoformat(), to_minor(parse_decimal(SG_SNAPSHOT[1]), "EUR"), "statement")

    icici, revolut, sg = [], [], []
    for i, (y, m, mon) in enumerate(MONTHS):
        mm = f"{m:02d}"
        icici += [
            _t(y, m, 1, "150000.00", "INR", f"NEFT-HDFCN52026{mm}0112345-ACME TECHNOLOGIES PVT LTD-SALARY {mon}"),
            _t(y, m, 10, "-25000.00", "INR", f"ACH/HDFC BANK LTD/EMI {mon} 2026/000123"),
            _t(y, m, 15, "-50000.00", "INR", "INF/NEFT/REVOLUT LTD/REMIT TO OWN EUR ACCOUNT"),
            _t(y, m, 22, "-649.00", "INR", f"UPI/4321999900{mm}/NETFLIX/netflix@icici/Subscription/ICICI BANK"),
            _t(y, m, 6, "-450.00", "INR", f"UPI/4321123456{mm}/SWIGGY/swiggy@axisbank/Payment/AXIS BANK"),
            _t(y, m, 19, "-620.00", "INR", f"UPI/4321123457{mm}/SWIGGY/swiggy@axisbank/Payment/AXIS BANK"),
        ]
        icici += [_t(y, m, d, f"-{amt}", "INR", f"UPI/43215555{mm}{d:0>2}/ZEPTO MARKETPLACE/zepto@ybl/Payment/YES BANK")
                  for d, amt in ZEPTO]
        revolut += [
            _t(y, m, 2, "200.00", "EUR", "Top-Up by *1234"),
            _t(y, m, 7, "-11.99", "EUR", "Spotify"),
            _t(y, m, 5, "-12.80", "EUR", "Uber"),
            _t(y, m, 18, "-9.40", "EUR", "Uber"),
            _t(y, m, 12, f"-{CARREFOUR[i]}", "EUR", "Carrefour City"),
        ]
        sg += [
            _t(y, m, 1, "2100.00", "EUR", f"VIR RECU 9988{mm}01 DE: EXEMPLE SARL MOTIF: SALAIRE {mon}"),
            _t(y, m, 2, "-200.00", "EUR", "VIR SEPA EMIS VERS REVOLUT TOP-UP"),
            _t(y, m, 5, "-850.00", "EUR", f"PRLV SEPA LOYER FONCIA PARIS REF 7788{mm}05"),
            _t(y, m, 24, "-19.99", "EUR", f"PRLV SEPA FREE MOBILE ECH/24{mm}26 ID EMETTEUR/FR12ZZZ123456"),
        ]
    ingest(conn, ids["icici"], "icici", "statement", icici)
    ingest(conn, ids["revolut"], "revolut", "statement", revolut)
    ingest(conn, ids["sg"], "sg", "statement", sg)
    detect_transfers(conn, accounts)
    categorize(conn)
    detect_recurring(conn)
