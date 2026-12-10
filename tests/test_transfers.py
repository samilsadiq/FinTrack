from conftest import FIXTURES, count

from fintrack.ingest.importer import import_file
from fintrack.ingest.transfers import detect_transfers


def test_pairs_sg_to_revolut_topup(conn, accounts):
    import_file(conn, accounts["sg"], FIXTURES / "societe_generale.csv")
    import_file(conn, accounts["revolut"], FIXTURES / "revolut.csv")
    detect_transfers(conn, accounts)
    rows = conn.execute(
        "SELECT a.key, t.amount_minor, t.transfer_group FROM transactions t JOIN accounts a ON a.id = t.account_id "
        "WHERE t.transfer_group IS NOT NULL ORDER BY a.key"
    ).fetchall()
    assert [(r["key"], r["amount_minor"]) for r in rows] == [("revolut", 20_000), ("sg", -20_000)]
    assert rows[0]["transfer_group"] == rows[1]["transfer_group"]


def test_keyword_marks_one_sided_remittance(conn, accounts):
    import_file(conn, accounts["icici"], FIXTURES / "icici_statement.csv")
    detect_transfers(conn, accounts)
    rows = conn.execute("SELECT description_raw FROM transactions WHERE is_transfer = 1").fetchall()
    assert [r[0] for r in rows] == ["INF/NEFT/REVOLUT LTD/REMIT TO OWN EUR ACCOUNT"]


def test_user_edited_rows_are_left_alone(conn, accounts):
    import_file(conn, accounts["icici"], FIXTURES / "icici_statement.csv")
    conn.execute("UPDATE transactions SET user_edited = 1 WHERE description_raw LIKE '%REVOLUT%'")
    conn.commit()
    assert detect_transfers(conn, accounts) == 0
    assert count(conn, "SELECT count(*) FROM transactions WHERE is_transfer = 1") == 0


def test_remembered_merchant_is_never_paired_as_transfer(conn, accounts):
    """A friend's +15 on Revolut must not pair with an unrelated -15 from SG when you filed that friend's
    payments under a category of your own."""
    from datetime import date

    from fintrack.categorize.engine import set_category
    from fintrack.ingest.models import ParsedTxn
    from fintrack.ingest.pipeline import ingest

    def add(key, day, amount, desc):
        acc = conn.execute("SELECT id FROM accounts WHERE key = ?", (key,)).fetchone()["id"]
        ingest(conn, acc, key, "statement", [ParsedTxn(date(2026, 11, day), amount, "EUR", desc)])

    add("revolut", 1, 800, "Transfer from ALEX FRIEND")
    first = conn.execute("SELECT id FROM transactions").fetchone()["id"]
    set_category(conn, first, "Bills & Utilities")              # remembered for the merchant
    add("revolut", 13, 1500, "Transfer from ALEX FRIEND")       # categorized later by that memory
    add("sg", 10, -1500, "VIR EUROPEEN EMIS LOGITEL POUR: SOMEONE ELSE")
    assert detect_transfers(conn, accounts) == 0
    assert conn.execute("SELECT count(*) FROM transactions WHERE is_transfer = 1").fetchone()[0] == 0
