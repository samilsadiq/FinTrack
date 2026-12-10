from pathlib import Path

import pytest

from fintrack.config import AccountConfig, Settings
from fintrack.db import connect, init_db, upsert_accounts

FIXTURES = Path(__file__).parent / "fixtures"

ACCOUNTS = [
    AccountConfig(key="icici", name="ICICI Savings", institution="ICICI Bank", country="IN", currency="INR",
                  statement_format="icici", alert_account_suffix="123", transfer_keywords=("REVOLUT",)),
    AccountConfig(key="revolut", name="Revolut", institution="Revolut", country="FR", currency="EUR",
                  statement_format="revolut"),
    AccountConfig(key="sg", name="Société Générale Savings", institution="Société Générale", country="FR",
                  currency="EUR", statement_format="societe_generale"),
]


@pytest.fixture
def accounts():
    return {a.key: a for a in ACCOUNTS}


@pytest.fixture
def conn(tmp_path):
    c = connect(tmp_path / "test.db")
    init_db(c)
    upsert_accounts(c, ACCOUNTS)
    yield c
    c.close()


@pytest.fixture
def settings(tmp_path):
    data = tmp_path / "data"
    return Settings(
        data_dir=data,
        enable_banking_app_id=None,
        enable_banking_key_path=None,
        enable_banking_redirect_url="https://localhost/callback",
        sync_backfill_days=90,
        llm_fallback_enabled=False,
        reporting_currency="EUR",
        fx_api_url="",  # never call the network from tests
    )


def count(conn, sql="SELECT count(*) FROM transactions", params=()):
    return conn.execute(sql, params).fetchone()[0]
