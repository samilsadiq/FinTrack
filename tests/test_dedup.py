import shutil
from datetime import date

from conftest import FIXTURES, count

from fintrack.ingest.importer import import_file
from fintrack.sync import run_sync

def test_reimporting_statement_adds_nothing(conn, accounts):
    first, _ = import_file(conn, accounts["icici"], FIXTURES / "icici_statement.csv")
    second, _ = import_file(conn, accounts["icici"], FIXTURES / "icici_statement.csv")
    assert (first.new, first.duplicate) == (8, 0)
    assert (second.new, second.duplicate) == (0, 8)
    assert count(conn) == 8


def test_identical_same_day_rows_are_both_kept(conn, accounts):
    import_file(conn, accounts["icici"], FIXTURES / "icici_statement.csv")
    assert count(conn, "SELECT count(*) FROM transactions WHERE merchant = 'Swiggy'") == 2


def test_enable_banking_then_csv_for_same_account(conn, accounts):
    eb, _ = import_file(conn, accounts["sg"], FIXTURES / "enable_banking_sg.json")
    eb_again, _ = import_file(conn, accounts["sg"], FIXTURES / "enable_banking_sg.json")
    assert (eb.new, eb_again.new, eb_again.duplicate) == (3, 0, 3)
    csv, _ = import_file(conn, accounts["sg"], FIXTURES / "societe_generale.csv")
    assert (csv.new, csv.reconciled) == (3, 3)
    assert count(conn) == 6


def test_rerunning_sync_same_day_adds_nothing(conn, accounts, settings):
    cfgs = list(accounts.values())
    for _ in range(2):
        inbox = settings.inbox_dir / "revolut"
        inbox.mkdir(parents=True, exist_ok=True)
        shutil.copy(FIXTURES / "revolut.csv", inbox / "revolut.csv")
        results = run_sync(conn, settings, cfgs, today=date(2026, 11, 25))
        assert results == {"enable_banking": "skipped", "inbox": "ok", "splitwise": "skipped", "fx": "skipped"}
    assert count(conn) == 7
    runs = conn.execute("SELECT rows_new, rows_duplicate FROM sync_runs WHERE source = 'inbox' ORDER BY id").fetchall()
    assert [tuple(r) for r in runs] == [(7, 0), (0, 7)]
    assert not list((settings.inbox_dir / "revolut").iterdir())  # files moved to processed/
