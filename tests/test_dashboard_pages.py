"""Dashboard pages render without errors, including empty views (no transactions in a category or month)."""

import sys
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

APP = Path(__file__).parents[1] / "app"
ACCOUNTS = """
[[account]]
key = "revolut"
name = "Revolut"
institution = "Revolut"
country = "FR"
currency = "EUR"
statement_format = "revolut"
"""


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    (tmp_path / "accounts.toml").write_text(ACCOUNTS)
    monkeypatch.setenv("FINTRACK_DATA_DIR", str(tmp_path))
    monkeypatch.syspath_prepend(str(APP))
    return tmp_path


def run(page, **state):
    at = AppTest.from_file(str(APP / "views" / page), default_timeout=30)
    for k, v in state.items():
        at.session_state[k] = v
    at.run()
    assert not at.exception, at.exception[0].message
    return at


@pytest.mark.parametrize("category", ["Entertainment", "Uncategorized"])
def test_category_page_with_no_transactions(data_dir, category):
    at = run("category.py", cat_name=category)
    assert any("No transactions" in i.value for i in at.info)


def test_transactions_page_with_no_matches(data_dir):
    run("transactions.py")


def test_spending_page_empty(data_dir):
    run("spending.py")


def test_splitwise_page_not_configured(data_dir, monkeypatch):
    monkeypatch.setenv("SPLITWISE_API_KEY", "")
    at = run("splitwise.py")
    assert any("isn't connected" in i.value for i in at.info)


def test_splitwise_page_configured_empty(data_dir, monkeypatch):
    monkeypatch.setenv("SPLITWISE_API_KEY", "test-key")
    run("splitwise.py")
