"""Build a demo database from synthetic data (no real bank data, no API keys needed).

    uv run python scripts/load_demo_data.py
    $env:FINTRACK_DATA_DIR = "demo_data"; uv run streamlit run app/dashboard.py      # Windows PowerShell
    FINTRACK_DATA_DIR=demo_data uv run streamlit run app/dashboard.py                 # macOS / Linux

Creates ./demo_data with three accounts (ICICI in INR, Revolut and Société Générale in EUR) and four months
of made-up transactions, categorised, with transfers and recurring payments detected.
"""

import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))

from synthetic import build_history  # noqa: E402

from fintrack.config import load_accounts  # noqa: E402
from fintrack.db import connect, init_db, upsert_accounts  # noqa: E402

ACCOUNTS = """
[[account]]
key = "icici"
name = "ICICI Savings"
institution = "ICICI Bank"
country = "IN"
currency = "INR"
statement_format = "icici"
transfer_keywords = ["REVOLUT"]

[[account]]
key = "revolut"
name = "Revolut"
institution = "Revolut"
country = "FR"
currency = "EUR"
statement_format = "revolut"

[[account]]
key = "sg"
name = "Société Générale"
institution = "Société Générale"
country = "FR"
currency = "EUR"
statement_format = "societe_generale"
"""


def main() -> None:
    data = ROOT / "demo_data"
    if data.exists():
        shutil.rmtree(data)
    data.mkdir()
    (data / "accounts.toml").write_text(ACCOUNTS, encoding="utf-8")
    accounts = load_accounts(data / "accounts.toml")
    conn = connect(data / "finance.db")
    init_db(conn)
    upsert_accounts(conn, accounts)
    build_history(conn, {a.key: a for a in accounts})
    n = conn.execute("SELECT count(*) FROM transactions").fetchone()[0]
    conn.close()
    print(f"Demo database ready: {data / 'finance.db'} ({n} synthetic transactions)")


if __name__ == "__main__":
    main()
