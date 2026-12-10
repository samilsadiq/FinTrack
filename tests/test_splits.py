"""Your share of a split bill counts as spending; the rest (owed by friends) and their repayments don't."""

import sqlite3
from datetime import date

import pytest

from fintrack.cashflow.forecast import daily_discretionary
from fintrack.cashflow.summary import monthly_cashflow
from fintrack.categorize.engine import set_category
from fintrack.db import SETTLED_CATEGORY, connect, init_db
from fintrack.reports import category_spend, category_transactions, top_merchants
from fintrack.splits import set_share, split_evenly


def add(conn, account, day, amount, merchant, desc=None):
    acc = conn.execute("SELECT id FROM accounts WHERE key = ?", (account,)).fetchone()["id"]
    with conn:
        return conn.execute(
            """INSERT INTO transactions (account_id, posted_date, amount_minor, currency, description_raw, merchant, source)
               VALUES (?, ?, ?, 'EUR', ?, ?, 'statement')""",
            (acc, day, amount, desc or merchant, merchant),
        ).lastrowid


@pytest.fixture
def trip(conn):
    airbnb = add(conn, "revolut", "2026-11-03", -80000, "AIRBNB")
    train = add(conn, "revolut", "2026-11-04", -12000, "SNCF")
    repay = [add(conn, "revolut", "2026-11-10", 20000, f"FRIEND {i}") for i in range(3)]
    set_category(conn, airbnb, "Travel", remember=False)
    set_category(conn, train, "Travel", remember=False)
    for r in repay:
        set_category(conn, r, SETTLED_CATEGORY, remember=False)
    return airbnb, train, repay


def test_split_evenly():
    assert split_evenly(-80000, 4) == -20000
    assert split_evenly(-1000, 3) == -333
    with pytest.raises(ValueError):
        split_evenly(-1000, 0)


def test_share_counts_only_your_part(conn, trip):
    airbnb, _, _ = trip
    assert category_spend(conn, "2026-11", "EUR")["Travel"] == 92000
    set_share(conn, airbnb, split_evenly(-80000, 4))
    assert category_spend(conn, "2026-11", "EUR")["Travel"] == 32000      # 200 + 120
    flow = monthly_cashflow(conn, ["2026-11"])[0]
    assert flow.expenses == 32000 and flow.income == 0                     # repayments aren't income
    assert {m.merchant: m.spend for m in top_merchants(conn, date(2026, 11, 1), date(2026, 11, 30), "EUR")}["AIRBNB"] == 20000


def test_share_sign_and_limits(conn, trip):
    airbnb, _, _ = trip
    set_share(conn, airbnb, 20000)  # positive input on a payment is taken as your part of it
    assert conn.execute("SELECT share_minor FROM transactions WHERE id = ?", (airbnb,)).fetchone()[0] == -20000
    with pytest.raises(ValueError):
        set_share(conn, airbnb, 90000)
    set_share(conn, airbnb, -80000)  # all of it = no split
    assert conn.execute("SELECT share_minor FROM transactions WHERE id = ?", (airbnb,)).fetchone()[0] is None
    set_share(conn, airbnb, 20000)
    set_share(conn, airbnb, None)
    assert category_spend(conn, "2026-11", "EUR")["Travel"] == 92000
    with pytest.raises(KeyError):
        set_share(conn, 99999, 100)


def test_category_transactions_add_up_to_the_chart(conn, trip):
    airbnb, train, _ = trip
    set_share(conn, airbnb, -20000)
    refund = add(conn, "sg", "2026-11-20", 3000, "SNCF REFUND")
    set_category(conn, refund, "Travel", remember=False)
    add(conn, "revolut", "2026-10-30", -5000, "HOTEL")  # other month: not listed
    lines = category_transactions(conn, "2026-11", "Travel", "EUR")
    assert {line.id for line in lines} == {airbnb, train, refund}
    assert -sum(line.counted_minor for line in lines) == category_spend(conn, "2026-11", "EUR")["Travel"] == 29000
    a = next(line for line in lines if line.id == airbnb)
    assert (a.amount_minor, a.share_minor, a.counted_minor) == (-80000, -20000, -20000)


def test_uncategorized_and_transfers_in_drilldown(conn):
    u = add(conn, "revolut", "2026-11-05", -1500, "MYSTERY")
    t = add(conn, "revolut", "2026-11-06", -5000, "TO SG")
    conn.execute("UPDATE transactions SET is_transfer = 1 WHERE id = ?", (t,))
    lines = category_transactions(conn, "2026-11", "Uncategorized", "EUR")
    assert [line.id for line in lines] == [u]


def test_forecast_uses_your_share(conn, trip):
    airbnb, _, _ = trip
    acc = conn.execute("SELECT id FROM accounts WHERE key = 'revolut'").fetchone()["id"]
    before = daily_discretionary(conn, acc, date(2026, 11, 30))
    set_share(conn, airbnb, -20000)
    assert daily_discretionary(conn, acc, date(2026, 11, 30)) > before   # less negative


def test_migration_adds_share_column(tmp_path):
    path = tmp_path / "old.db"
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE transactions (id INTEGER PRIMARY KEY, account_id INTEGER, posted_date TEXT, "
                "amount_minor INTEGER, currency TEXT, description_raw TEXT, merchant TEXT)")
    old.commit()
    old.close()
    c = connect(path)
    init_db(c)
    assert "share_minor" in {r[1] for r in c.execute("PRAGMA table_info(transactions)")}
    init_db(c)  # idempotent
