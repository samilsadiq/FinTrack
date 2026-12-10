import json
from datetime import date
from types import SimpleNamespace

import pytest
from conftest import FIXTURES, count

from fintrack.categorize.engine import categorize, forget_merchant, set_category
from fintrack.categorize.llm import LLMCategorizer, LLMItem, build_payload, make_llm
from fintrack.categorize.rules import add_rule, first_match, load_rules, rule_matches
from fintrack.db import category_id
from fintrack.ingest.importer import import_file
from fintrack.ingest.models import ParsedTxn
from fintrack.ingest.pipeline import ingest
from fintrack.ingest.transfers import detect_transfers

def load_all(conn, accounts):
    import_file(conn, accounts["icici"], FIXTURES / "icici_statement.csv")
    import_file(conn, accounts["sg"], FIXTURES / "enable_banking_sg.json")
    import_file(conn, accounts["sg"], FIXTURES / "societe_generale.csv")
    import_file(conn, accounts["revolut"], FIXTURES / "revolut.csv")
    detect_transfers(conn, accounts)


def category_of(conn, merchant):
    rows = conn.execute(
        """SELECT c.name, t.category_source FROM transactions t LEFT JOIN categories c ON c.id = t.category_id
           WHERE t.merchant = ? ORDER BY t.id""", (merchant,)
    ).fetchall()
    return [(r[0], r[1]) for r in rows]


def add_txn(conn, account_key, description, amount_minor, day=26, currency="INR", source="statement"):
    account_id = conn.execute("SELECT id FROM accounts WHERE key = ?", (account_key,)).fetchone()[0]
    ingest(conn, account_id, account_key, source, [ParsedTxn(date(2026, 11, day), amount_minor, currency, description)])


# ---------- rule matching ----------

def test_rule_match_types_and_conditions(conn):
    add_rule(conn, "coffee corner", "Dining & Food Delivery", priority=1)
    add_rule(conn, r"^GYM\b", "Health", match_type="regex", priority=1)
    add_rule(conn, "Book Depot", "Education", match_type="exact", field="merchant", priority=1)
    add_rule(conn, "BONUS", "Salary", priority=1, amount_min_minor=1)
    sg_id = conn.execute("SELECT id FROM accounts WHERE key = 'sg'").fetchone()[0]
    add_rule(conn, "LIVRET", "Investments & Savings", priority=1, account_id=sg_id)
    rules = load_rules(conn)

    def cat(description, merchant=None, amount=-100, account_id=1):
        r = first_match(rules, description=description, merchant=merchant, amount_minor=amount, account_id=account_id)
        return conn.execute("SELECT name FROM categories WHERE id = ?", (r.category_id,)).fetchone()[0] if r else None

    assert cat("UPI/123/Coffee  Corner/x@y") == "Dining & Food Delivery"   # contains, case/space-insensitive
    assert cat("GYM MEMBERSHIP") == "Health" and cat("BIG GYM") is None      # regex anchored
    assert cat("anything", merchant="book depot") == "Education"             # exact on merchant
    assert cat("anything", merchant="Book Depot Annex") is None
    assert cat("ANNUAL BONUS", amount=50_000) == "Salary"                    # credit-only
    assert cat("ANNUAL BONUS", amount=-50_000) is None
    assert cat("VIR LIVRET A", account_id=sg_id) == "Investments & Savings"  # account-restricted
    assert cat("VIR LIVRET A", account_id=sg_id + 1) is None


def test_rule_priority_specific_beats_general(conn):
    rules = load_rules(conn)
    uber_eats = first_match(rules, description="UBER EATS PARIS", merchant="Uber Eats Paris", amount_minor=-2000, account_id=2)
    uber = first_match(rules, description="Uber", merchant="Uber", amount_minor=-1280, account_id=2)
    assert uber_eats.category_id == category_id(conn, "Dining & Food Delivery")
    assert uber.category_id == category_id(conn, "Transport")


def test_bad_regex_rejected(conn):
    with pytest.raises(Exception):
        add_rule(conn, "([unclosed", "Health", match_type="regex")


# ---------- engine on fixture data ----------

def test_fixture_transactions_categorized_by_rules(conn, accounts):
    load_all(conn, accounts)
    stats = categorize(conn)
    assert stats.none == 0 and stats.llm == 0
    expected = {
        "Acme Technologies": "Salary", "Swiggy": "Dining & Food Delivery", "Zepto Marketplace": "Groceries",
        "Hdfc Bank": "Loan & EMI", "ATM Cash Withdrawal": "Cash Withdrawal", "Netflix": "Subscriptions",
        "Carrefour City": "Groceries", "Uber": "Transport",
        "Boulangerie Paul": "Dining & Food Delivery", "Exemple": "Salary", "Loyer Foncia Paris": "Rent & Housing",
        "Monoprix Paris 15": "Groceries", "Caf De Paris": "Other Income", "Free Mobile": "Bills & Utilities",
    }
    for merchant, category in expected.items():
        got = category_of(conn, merchant)
        assert got and all(c == (category, "rule") for c in got), (merchant, got)
    # Revolut currency exchange is a transfer by rule; top-up and remittance by transfer detection
    assert count(conn, "SELECT count(*) FROM transactions WHERE is_transfer = 1") == 4


def test_unmatched_stays_uncategorized_without_llm(conn, accounts):
    add_txn(conn, "icici", "UPI/432100000001/SHARMA TRADERS/sharma@okaxis/Payment", -35_000)
    stats = categorize(conn)
    assert stats.none == 1
    assert category_of(conn, "Sharma Traders") == [(None, "none")]


def test_categorize_is_idempotent(conn, accounts):
    load_all(conn, accounts)
    categorize(conn)
    assert categorize(conn).changed == 0


# ---------- correction memory ----------

def test_correction_applies_to_merchant_past_and_future(conn, accounts):
    load_all(conn, accounts)
    categorize(conn)
    swiggy_id = conn.execute("SELECT id FROM transactions WHERE merchant = 'Swiggy' ORDER BY id LIMIT 1").fetchone()[0]
    assert set_category(conn, swiggy_id, "Groceries") == 2         # both Swiggy rows
    assert category_of(conn, "Swiggy") == [("Groceries", "user")] * 2
    categorize(conn)                                                # a re-run doesn't undo it
    assert category_of(conn, "Swiggy") == [("Groceries", "user")] * 2
    add_txn(conn, "icici", "UPI/432177770003/SWIGGY/swiggy@axisbank/Payment", -61_000)
    categorize(conn)                                                # new row from that merchant
    assert category_of(conn, "Swiggy") == [("Groceries", "user")] * 3


def test_correction_beats_rule_and_matches_across_sources(conn, accounts):
    add_txn(conn, "icici", "UPI/432155550001/ZEPTO MARKETPLACE/zepto@ybl/Payment", -124_050, day=20,
            source="enable_banking")
    categorize(conn)
    txn_id = conn.execute("SELECT id FROM transactions WHERE merchant = 'Zepto Marketplace'").fetchone()[0]
    set_category(conn, txn_id, "Dining & Food Delivery")
    # Later a statement UPI line for the same merchant (different description wording)
    add_txn(conn, "icici", "UPI/432155550009/ZEPTO MARKETPLACE/zepto@ybl/Payment/YES BANK", -9_900)
    categorize(conn)
    assert category_of(conn, "Zepto Marketplace") == [("Dining & Food Delivery", "user")] * 2


def test_only_this_does_not_remember(conn, accounts):
    import_file(conn, accounts["revolut"], FIXTURES / "revolut.csv")
    categorize(conn)
    first, second = [r[0] for r in conn.execute("SELECT id FROM transactions WHERE merchant = 'Boulangerie Paul' ORDER BY id")]
    assert set_category(conn, first, "Gifts & Donations", remember=False) == 1
    assert count(conn, "SELECT count(*) FROM merchant_overrides") == 0
    categorize(conn)
    rows = dict((r[0], (r[1], r[2])) for r in conn.execute(
        "SELECT t.id, c.name, t.category_source FROM transactions t JOIN categories c ON c.id = t.category_id "
        "WHERE t.merchant = 'Boulangerie Paul'"))
    assert rows[first] == ("Gifts & Donations", "user")
    assert rows[second] == ("Dining & Food Delivery", "rule")


def test_hand_edited_rows_survive_new_rules(conn, accounts):
    import_file(conn, accounts["revolut"], FIXTURES / "revolut.csv")
    categorize(conn)
    uber = conn.execute("SELECT id FROM transactions WHERE merchant = 'Uber'").fetchone()[0]
    set_category(conn, uber, "Travel", remember=False)
    add_rule(conn, "UBER", "Entertainment", priority=1)
    categorize(conn)
    assert category_of(conn, "Uber") == [("Travel", "user")]


def test_correction_to_transfer_category_sets_flag(conn, accounts):
    add_txn(conn, "icici", "IMPS/432100000002/SELF ACCOUNT HDFC/Transfer", -1_000_000)
    categorize(conn)
    txn_id = conn.execute("SELECT id FROM transactions").fetchone()[0]
    set_category(conn, txn_id, "Transfer Between Own Accounts")
    assert conn.execute("SELECT is_transfer FROM transactions WHERE id = ?", (txn_id,)).fetchone()[0] == 1


def test_forget_merchant_falls_back_to_rules(conn, accounts):
    import_file(conn, accounts["revolut"], FIXTURES / "revolut.csv")
    categorize(conn)
    uber = conn.execute("SELECT id FROM transactions WHERE merchant = 'Uber'").fetchone()[0]
    set_category(conn, uber, "Travel", remember=True)
    add_txn(conn, "revolut", "Uber", -1_550, currency="EUR")
    categorize(conn)
    assert forget_merchant(conn, "UBER")
    categorize(conn)
    got = category_of(conn, "Uber")
    assert got[0] == ("Travel", "user")          # the row you edited by hand keeps your choice
    assert got[1] == ("Transport", "rule")       # the remembered-only row falls back to the rule


# ---------- LLM fallback ----------

class FakeLLM:
    def __init__(self, answers):
        self.answers = answers
        self.calls = []

    def classify(self, items, categories):
        self.calls.append(items)
        return {i: self.answers[it.merchant] for i, it in enumerate(items) if it.merchant in self.answers}


def test_llm_disabled_by_default(settings):
    assert settings.llm_fallback_enabled is False
    assert make_llm(settings) is None


def test_llm_fills_gaps_once_per_merchant_and_reuses_answers(conn, accounts):
    add_txn(conn, "icici", "UPI/432100000001/SHARMA TRADERS/sharma@okaxis/Payment", -35_000, day=20)
    add_txn(conn, "icici", "UPI/432100000004/SHARMA TRADERS/sharma@okaxis/Payment", -12_000, day=21)
    add_txn(conn, "icici", "UPI/432100000005/MYSTERY CO/m@okaxis/Payment", -5_000, day=21)
    llm = FakeLLM({"Sharma Traders": "Groceries", "Mystery Co": "Not A Category"})
    stats = categorize(conn, llm=llm)
    assert len(llm.calls) == 1 and len(llm.calls[0]) == 2          # one question per merchant
    assert category_of(conn, "Sharma Traders") == [("Groceries", "llm")] * 2
    assert category_of(conn, "Mystery Co") == [(None, "none")]      # invalid answer ignored
    assert stats.llm == 2 and stats.none == 1
    add_txn(conn, "icici", "UPI/432100000006/SHARMA TRADERS/sharma@okaxis/Payment", -8_000, day=25)
    categorize(conn, llm=llm)
    asked = [it.merchant for call in llm.calls[1:] for it in call]
    assert "Sharma Traders" not in asked                             # reused, not asked again
    assert category_of(conn, "Sharma Traders") == [("Groceries", "llm")] * 3


def test_rules_and_corrections_win_over_llm(conn, accounts):
    import_file(conn, accounts["revolut"], FIXTURES / "revolut.csv")
    llm = FakeLLM({"Uber": "Travel"})
    categorize(conn, llm=llm)
    assert all(it.merchant != "Uber" for call in llm.calls for it in call)


def test_llm_payload_has_only_merchant_amount_currency():
    payload = build_payload([LLMItem("Card 4532 1234 Shop 778899", -45_000, "INR")])
    assert payload == [{"i": 0, "merchant": "Card Shop", "amount": -450.0, "currency": "INR"}]


def _fake_response(text, stop_reason="end_turn"):
    return SimpleNamespace(stop_reason=stop_reason,
                           content=[SimpleNamespace(type="thinking", thinking=""), SimpleNamespace(type="text", text=text)])


class FakeClient:
    def __init__(self, response=None, error=None):
        self.kwargs = None
        outer = self

        class Messages:
            def create(self, **kwargs):
                outer.kwargs = kwargs
                if error:
                    raise error
                return response

        self.beta = SimpleNamespace(messages=Messages())


def test_llm_client_request_and_parsing():
    client = FakeClient(_fake_response(json.dumps({"results": [
        {"i": 0, "category": "Groceries"}, {"i": 1, "category": "Unknown"}]})))
    llm = LLMCategorizer(model="claude-opus-5-5", client=client)
    out = llm.classify([LLMItem("Sharma Traders", -35_000, "INR"), LLMItem("Xyz", -100, "EUR")],
                       ["Groceries", "Shopping"])
    assert out == {0: "Groceries"}
    kw = client.kwargs
    assert kw["model"] == "claude-opus-5-5"
    schema_enum = kw["output_config"]["format"]["schema"]["properties"]["results"]["items"]["properties"]["category"]["enum"]
    assert schema_enum == ["Groceries", "Shopping", "Unknown"]
    sent = json.loads(kw["messages"][0]["content"])
    assert set(sent["transactions"][0]) == {"i", "merchant", "amount", "currency"}


def test_llm_refusal_and_errors_never_raise():
    refused = LLMCategorizer(client=FakeClient(_fake_response("", stop_reason="refusal")))
    assert refused.classify([LLMItem("A", -1, "EUR")], ["Groceries"]) == {}
    broken = LLMCategorizer(client=FakeClient(error=RuntimeError("network down")))
    assert broken.classify([LLMItem("A", -1, "EUR")], ["Groceries"]) == {}
