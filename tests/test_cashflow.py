from datetime import date

import httpx
import pytest
from synthetic import TODAY, build_history

from fintrack.cashflow.forecast import combined_forecast, daily_discretionary, forecast_all
from fintrack.cashflow.fx import MissingRate, RateTable, fetch_rates
from fintrack.cashflow.recurring import add_months, detect_recurring, set_status, upcoming
from fintrack.cashflow.summary import current_balances, month_list, monthly_cashflow


@pytest.fixture
def history(conn, accounts):
    build_history(conn, accounts)
    return conn


def _rates(conn, rows):
    with conn:
        conn.executemany("INSERT INTO fx_rates (date, base, quote, rate) VALUES (?, 'EUR', ?, ?)", rows)
    return RateTable(conn)


# ---------- cash-flow totals ----------

def test_month_list():
    assert month_list(date(2026, 2, 10), 3) == ["2025-12", "2026-01", "2026-02"]


def test_monthly_totals_per_currency(history):
    flows = {(f.month, f.currency): f for f in monthly_cashflow(history, ["2026-11"])}
    inr, eur = flows[("2026-11", "INR")], flows[("2026-11", "EUR")]
    assert (inr.income, inr.expenses, inr.net) == (15_000_000, 3_133_975, 11_866_025)
    assert (eur.income, eur.expenses, eur.net) == (210_000, 93_918, 116_082)
    assert inr.by_category["Loan & EMI"] == -2_500_000
    assert "Transfer Between Own Accounts" not in inr.by_category   # transfers excluded


def test_every_month_identical_in_synthetic_history(history):
    flows = monthly_cashflow(history, month_list(TODAY, 4))
    inr = [f for f in flows if f.currency == "INR"]
    assert [f.income for f in inr] == [15_000_000] * 4 and len({f.expenses for f in inr}) == 1


def test_uncategorized_counts_by_sign(conn, accounts):
    from fintrack.ingest.models import ParsedTxn
    from fintrack.ingest.pipeline import ingest

    ingest(conn, 1, "icici", "statement", [ParsedTxn(date(2026, 11, 3), 5_000, "INR", "MYSTERY CREDIT"),
                                           ParsedTxn(date(2026, 11, 4), -2_000, "INR", "MYSTERY DEBIT")])
    (flow,) = monthly_cashflow(conn, ["2026-11"])
    assert (flow.income, flow.expenses, flow.by_category["Uncategorized"]) == (5_000, 2_000, 3_000)


def test_combined_totals_convert_at_transaction_date(history):
    rates = _rates(history, [("2026-07-01", "INR", 25.0)])
    (flow,) = monthly_cashflow(history, ["2026-11"], combined_currency="EUR", rates=rates)
    assert flow.currency == "EUR"
    assert flow.income == 210_000 + 600_000          # 2,100 EUR + 150,000 INR / 25
    assert flow.expenses == 93_918 + 125_359          # 939.18 EUR + 31,339.75 INR / 25
    assert flow.net == flow.income - flow.expenses


# ---------- FX ----------

def test_rate_lookup_uses_previous_business_day(conn):
    rates = _rates(conn, [("2026-11-20", "INR", 101.85), ("2026-11-23", "INR", 101.6395)])
    assert rates.rate("INR", date(2026, 11, 22)) == 101.85      # Sunday -> Friday
    assert rates.rate("INR", date(2026, 11, 23)) == 101.6395
    assert rates.rate("INR", date(2026, 1, 1)) == 101.85        # before first stored -> earliest
    assert rates.convert(10_185_000, "INR", "EUR", date(2026, 11, 21)) == 100_000
    assert rates.convert(100_000, "EUR", "EUR", date(2026, 11, 21)) == 100_000
    with pytest.raises(MissingRate):
        rates.rate("USD", date(2026, 11, 21))


def test_fetch_rates_parses_frankfurter_response(conn):
    def handler(request: httpx.Request):
        assert request.url.path.endswith("/2026-11-16..2026-11-17")
        assert request.url.params["base"] == "EUR" and request.url.params["symbols"] == "INR"
        return httpx.Response(200, json={"base": "EUR", "rates": {"2026-11-16": {"INR": 103.452}, "2026-11-17": {"INR": 102.72}}})

    http = httpx.Client(transport=httpx.MockTransport(handler), base_url="https://fx.test")
    n = fetch_rates(conn, date(2026, 11, 16), date(2026, 11, 17), ["INR", "EUR"], api_url="https://fx.test/v1", http=http)
    assert n == 2
    assert RateTable(conn).rate("INR", date(2026, 11, 17)) == 102.72


# ---------- balances ----------

def test_balances_from_snapshot_and_from_opening(history):
    b = {x.key: x for x in current_balances(history, TODAY)}
    assert b["sg"].balance_minor == 150_000 + 210_000 - 20_000 - 85_000 - 1_999   # Oct 31 snapshot + November
    assert b["sg"].snapshot_date == date(2026, 10, 31)
    assert b["icici"].balance_minor == 8_000_000 + 4 * 6_866_025                 # opening + 4 identical months
    assert b["icici"].snapshot_date is None


# ---------- recurring ----------

def test_recurring_patterns_detected(history):
    found = {(r["key"], r["merchant"], r["cadence"]) for r in history.execute(
        "SELECT a.key, r.merchant, r.cadence FROM recurring r JOIN accounts a ON a.id = r.account_id")}
    assert found == {
        ("icici", "ACME TECHNOLOGIES", "monthly"), ("icici", "HDFC BANK", "monthly"),
        ("icici", "REVOLUT", "monthly"), ("icici", "NETFLIX", "monthly"),
        ("revolut", "TOP-UP BY *1234", "monthly"), ("revolut", "SPOTIFY", "monthly"),
        ("sg", "EXEMPLE", "monthly"), ("sg", "REVOLUT TOP-UP", "monthly"),
        ("sg", "LOYER FONCIA PARIS", "monthly"), ("sg", "FREE MOBILE", "monthly"),
    }  # Zepto (weekly-ish, varying amounts), Swiggy, Uber and Carrefour (irregular) are not recurring
    netflix = history.execute("SELECT * FROM recurring WHERE merchant = 'NETFLIX'").fetchone()
    assert (netflix["expected_amount_minor"], netflix["last_seen"], netflix["next_due"]) == (-64_900, "2026-11-22", "2026-12-22")
    assert history.execute("SELECT count(*) FROM transactions WHERE recurring_id = ?", (netflix["id"],)).fetchone()[0] == 4


def test_status_survives_redetection_and_ignored_is_skipped(history):
    netflix_id = history.execute("SELECT id FROM recurring WHERE merchant = 'NETFLIX'").fetchone()[0]
    set_status(history, netflix_id, "ignored")
    assert detect_recurring(history) == (0, 10)
    assert history.execute("SELECT status FROM recurring WHERE id = ?", (netflix_id,)).fetchone()[0] == "ignored"
    assert all(u.merchant != "NETFLIX" for u in upcoming(history, TODAY, 30))


def test_upcoming_overdue_and_lapsed(history):
    late = {u.merchant: u for u in upcoming(history, date(2026, 12, 26), 3)}
    assert late["NETFLIX"].overdue and late["NETFLIX"].due == date(2026, 12, 26)   # due Dec 22, 4 days late
    assert upcoming(history, date(2027, 2, 15), 3) == []                             # months late: stopped


def test_add_months_clamps_day():
    assert add_months(date(2026, 1, 31), 1) == date(2026, 2, 28)
    assert add_months(date(2026, 11, 30), 3) == date(2027, 2, 28)


# ---------- forecast ----------

def test_forecast_sg_exact(history):
    f = {x.key: x for x in forecast_all(history, TODAY, 30)}["sg"]
    assert f.start_balance == 253_001 and f.daily_discretionary == 0
    assert [(e.due, e.amount_minor) for e in f.events] == [
        (date(2026, 12, 1), 210_000), (date(2026, 12, 2), -20_000), (date(2026, 12, 5), -85_000), (date(2026, 12, 24), -1_999)]
    assert f.end_balance == 253_001 + 210_000 - 20_000 - 85_000 - 1_999
    assert f.lowest == (TODAY, 253_001)
    assert len(f.points) == 31 and f.points[-1][0] == date(2026, 12, 25)


def test_forecast_icici_with_discretionary_spend(history):
    # Non-recurring spend Aug 27–Nov 25 (91 days): 3 months x (Zepto 4,620.75 + Swiggy 1,070) = 17,072.25 INR
    assert daily_discretionary(history, 1, TODAY) == round(-1_707_225 / 91) == -18_761
    f = {x.key: x for x in forecast_all(history, TODAY, 30)}["icici"]
    assert f.start_balance == 35_464_100
    assert f.end_balance == 35_464_100 + (15_000_000 - 2_500_000 - 5_000_000 - 64_900) + 30 * -18_761
    assert f.lowest == (date(2026, 11, 30), 35_464_100 - 5 * 18_761)   # just before salary on Dec 1


def test_combined_forecast(history):
    rates = _rates(history, [("2026-11-24", "INR", 100.0)])
    forecasts = forecast_all(history, TODAY, 30)
    total = combined_forecast(forecasts, "EUR", rates, TODAY)
    expected_now = sum(rates.convert(f.start_balance, f.currency, "EUR", TODAY) for f in forecasts)
    assert total[0] == (TODAY, expected_now) and len(total) == 31


def test_combined_forecast_same_currency_needs_no_rates(history):
    eur = [f for f in forecast_all(history, TODAY, 30) if f.currency == "EUR"]
    assert len(eur) == 2
    total = combined_forecast(eur, "EUR", None, TODAY)
    assert [t for _, t in total] == [sum(f.points[i][1] for f in eur) for i in range(31)]


def test_manual_recurring_item(history):
    from fintrack.cashflow.recurring import add_manual, remove

    rec = add_manual(history, 2, "Monthly allowance", 30_000, "EUR", "monthly", date(2026, 10, 3))
    # Entered by hand and already past: rolls forward instead of lapsing like a detected item would
    events = [u for u in upcoming(history, TODAY, 30) if u.recurring_id == rec]
    assert [(u.due, u.amount_minor, u.overdue) for u in events] == [(date(2026, 12, 3), 30_000, False)]
    far = [u for u in upcoming(history, date(2027, 6, 1), 5) if u.recurring_id == rec]
    assert [u.due for u in far] == [date(2027, 6, 3)]
    # Feeds the forecast
    revolut = {f.key: f for f in forecast_all(history, TODAY, 30)}["revolut"]
    assert any(e.recurring_id == rec for e in revolut.events)
    # Adding the same item again updates it; status is confirmed; detection leaves it alone
    assert add_manual(history, 2, "monthly ALLOWANCE", 35_000, "EUR", "monthly", date(2026, 12, 5)) == rec
    detect_recurring(history)
    row = history.execute("SELECT * FROM recurring WHERE id = ?", (rec,)).fetchone()
    assert (row["expected_amount_minor"], row["status"], row["last_seen"]) == (35_000, "confirmed", None)
    with pytest.raises(ValueError):
        add_manual(history, 2, "x", 0, "EUR", "monthly", TODAY)
    assert remove(history, rec) and not remove(history, rec)


def test_edited_recurring_item_survives_detection(history):
    from fintrack.cashflow.recurring import update_item

    netflix = history.execute("SELECT * FROM recurring WHERE merchant = 'NETFLIX'").fetchone()
    update_item(history, netflix["id"], name="Netflix Premium", amount_minor=-79_900, cadence="monthly",
                next_due=date(2026, 12, 20), category_id=netflix["category_id"], status="detected")
    detect_recurring(history)   # sees the old NETFLIX payments again
    row = history.execute("SELECT * FROM recurring WHERE id = ?", (netflix["id"],)).fetchone()
    assert (row["merchant"], row["expected_amount_minor"], row["next_due"], row["status"], row["last_seen"]) == \
        ("NETFLIX PREMIUM", -79_900, "2026-12-20", "confirmed", None)
    # The renamed item keeps its payments: detection must not create a second NETFLIX item
    assert history.execute("SELECT count(*) FROM recurring WHERE merchant = 'NETFLIX'").fetchone()[0] == 0
    linked = history.execute("SELECT count(*) FROM transactions WHERE recurring_id = ?", (netflix["id"],)).fetchone()[0]
    assert linked == 4
    # Renaming onto another item of the same account and cadence is refused
    emi = history.execute("SELECT id FROM recurring WHERE merchant = 'HDFC BANK'").fetchone()[0]
    with pytest.raises(ValueError, match="already"):
        update_item(history, emi, name="Netflix Premium", amount_minor=-1, cadence="monthly",
                    next_due=date(2026, 12, 1), category_id=None, status="confirmed")


def test_transaction_made_recurring(history):
    from fintrack.cashflow.recurring import recurring_from_transaction

    uber = history.execute(
        "SELECT id, amount_minor FROM transactions WHERE merchant = 'Uber' ORDER BY posted_date DESC LIMIT 1").fetchone()
    before = daily_discretionary(history, 2, TODAY)
    rec = recurring_from_transaction(history, uber["id"], "monthly")
    assert history.execute("SELECT recurring_id FROM transactions WHERE id = ?", (uber["id"],)).fetchone()[0] == rec
    item = history.execute("SELECT * FROM recurring WHERE id = ?", (rec,)).fetchone()
    assert (item["merchant"], item["expected_amount_minor"], item["status"]) == ("UBER", uber["amount_minor"], "confirmed")
    events = [u for u in upcoming(history, TODAY, 30) if u.recurring_id == rec]
    assert len(events) == 1 and events[0].due > TODAY
    assert daily_discretionary(history, 2, TODAY) > before    # no longer counted in day-to-day spending too


def test_settled_with_friends_leaves_spending_but_not_balance(history):
    from fintrack.categorize.engine import set_category
    from fintrack.db import SETTLED_CATEGORY

    bal_before = {b.key: b.balance_minor for b in current_balances(history, TODAY)}
    swiggy = history.execute(
        "SELECT id FROM transactions WHERE merchant = 'Swiggy' AND posted_date LIKE '2026-11%' ORDER BY id LIMIT 1"
    ).fetchone()[0]
    assert set_category(history, swiggy, SETTLED_CATEGORY, remember=False) == 1
    (inr,) = [f for f in monthly_cashflow(history, ["2026-11"]) if f.currency == "INR"]
    assert inr.expenses == 3_133_975 - 45_000                       # the ₹450 no longer counts as spending
    assert history.execute("SELECT is_transfer FROM transactions WHERE id = ?", (swiggy,)).fetchone()[0] == 1
    assert {b.key: b.balance_minor for b in current_balances(history, TODAY)} == bal_before   # balance unchanged
    other = history.execute("SELECT count(*) FROM transactions WHERE merchant = 'Swiggy' AND is_transfer = 0").fetchone()[0]
    assert other == 7                                               # other Swiggy payments untouched
