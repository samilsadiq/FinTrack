from datetime import date, datetime

import pytest
from synthetic import TODAY, build_history

from fintrack.cashflow.fx import RateTable
from fintrack.reports import (
    attention_counts, budget_vs_actual, budgets_for, category_spend, consent_warnings, prev_month, set_budget,
    sync_status, top_merchants, transactions,
)


@pytest.fixture
def history(conn, accounts):
    build_history(conn, accounts)
    return conn


def test_prev_month():
    assert prev_month("2026-01") == "2025-12" and prev_month("2026-11") == "2026-10"


def test_category_spend_excludes_income_and_transfers(history):
    inr = category_spend(history, "2026-11", "INR")
    assert inr == {"Loan & EMI": 2_500_000, "Groceries": 462_075, "Dining & Food Delivery": 107_000, "Subscriptions": 64_900}
    eur = category_spend(history, "2026-11", "EUR")
    assert eur["Rent & Housing"] == 85_000 and sum(eur.values()) == 93_918
    assert list(inr) == sorted(inr, key=lambda k: -inr[k])   # largest first


def test_category_spend_combined(history):
    with history:
        history.execute("INSERT INTO fx_rates VALUES ('2026-07-01', 'EUR', 'INR', 25.0)")
    combined = category_spend(history, "2026-11", "EUR", combined=True, rates=RateTable(history))
    assert combined["Loan & EMI"] == 100_000 and combined["Rent & Housing"] == 85_000


def test_top_merchants(history):
    top = top_merchants(history, date(2026, 11, 1), date(2026, 11, 30), "INR", limit=3)
    assert [(m.merchant, m.spend, m.count) for m in top] == [
        ("Hdfc Bank", 2_500_000, 1), ("Zepto Marketplace", 462_075, 4), ("Swiggy", 107_000, 2)]
    assert all(m.merchant != "Revolut" for m in top_merchants(history, date(2026, 8, 1), TODAY, "INR"))


def test_budgets_carry_forward_and_compare(history):
    set_budget(history, "Groceries", "2026-10", 400_000, "INR")
    set_budget(history, "Subscriptions", "2026-11", 50_000, "INR")
    set_budget(history, "Groceries", "2026-12", 0, "INR")            # removed from December
    assert budgets_for(history, "2026-09", "INR") == {}
    assert budgets_for(history, "2026-11", "INR") == {"Groceries": 400_000, "Subscriptions": 50_000}
    assert budgets_for(history, "2026-12", "INR") == {"Subscriptions": 50_000}
    lines = {b.category: b for b in budget_vs_actual(history, "2026-11", "INR")}
    assert lines["Groceries"].actual == 462_075 and lines["Groceries"].over
    assert lines["Subscriptions"].remaining == 50_000 - 64_900
    assert budgets_for(history, "2026-11", "EUR") == {}              # budgets are per currency


def test_sync_status_and_attention(history):
    with history:
        history.executemany(
            "INSERT INTO sync_runs (source, started_at, finished_at, status, error) VALUES (?, ?, ?, ?, ?)",
            [("inbox", "2026-11-24T23:30:00", "2026-11-24T23:30:09", "ok", None),
             ("enable_banking", "2026-11-24T23:30:09", "2026-11-24T23:30:12", "ok", None),
             ("enable_banking", "2026-11-25T23:30:09", "2026-11-25T23:30:10", "error", "HTTPStatusError: 401"),
             ("fx", "2026-11-25T23:31:00", "2026-11-25T23:31:01", "ok", None)],
        )
    s = sync_status(history)
    assert s.last_success == datetime(2026, 11, 24, 23, 30, 12)       # fx runs don't count
    assert s.failing_sources == [("enable_banking", "HTTPStatusError: 401")]
    assert attention_counts(history) == {"needs_review": 0, "uncategorized": 0}


def test_consent_warnings(history):
    with history:
        history.execute("INSERT INTO bank_consents (account_id, valid_until) VALUES (3, '2026-12-01T00:00:00Z')")
        history.execute("INSERT INTO bank_consents (account_id, valid_until) VALUES (2, '2027-05-01T00:00:00+00:00')")
    assert consent_warnings(history, TODAY) == [("Société Générale Savings", date(2026, 12, 1))]


def test_transactions_filters(history):
    assert len(transactions(history, category="Transfers")) == 12          # 4 months x (ICICI, SG, Revolut sides)
    assert {r["account"] for r in transactions(history, account_keys=["sg"])} == {"sg"}
    rows = transactions(history, search="netflix", start=date(2026, 10, 1))
    assert [r["posted_date"] for r in rows] == ["2026-11-22", "2026-10-22"]
    assert transactions(history, category="Uncategorized") == []


def test_shares_and_merchant_exclusion(history):
    from fintrack.reports import shares

    eur = category_spend(history, "2026-11", "EUR")
    all_shares = shares(eur)
    assert abs(sum(all_shares.values()) - 1) < 1e-9
    assert round(all_shares["Rent & Housing"], 4) == round(85_000 / 93_918, 4)
    no_rent = shares(eur, {"Rent & Housing"})
    assert "Rent & Housing" not in no_rent and abs(sum(no_rent.values()) - 1) < 1e-9
    assert round(no_rent["Bills & Utilities"], 4) == round(1_999 / (93_918 - 85_000), 4)
    assert shares({}, set()) == {} and shares({"Rent & Housing": 100}, {"Rent & Housing"}) == {}
    top = top_merchants(history, date(2026, 11, 1), date(2026, 11, 30), "EUR", exclude_categories={"Rent & Housing"})
    assert all(m.merchant != "Loyer Foncia Paris" for m in top) and top


def test_category_trend_matches_monthly_spend(history):
    from fintrack.cashflow.summary import month_list
    from fintrack.reports import category_trend

    months = month_list(date(2026, 11, 1), 12)
    kept, trend = category_trend(history, months, "EUR")
    assert kept and kept[-1] == "2026-11" and len(kept) <= 12
    first = history.execute("SELECT min(substr(posted_date, 1, 7)) FROM transactions").fetchone()[0]
    assert kept[0] == max(first, months[0])
    for i, m in enumerate(kept):
        spend = category_spend(history, m, "EUR")
        assert {c: v[i] for c, v in trend.items() if v[i]} == spend
    totals = [sum(v) for v in trend.values()]
    assert totals == sorted(totals, reverse=True)
