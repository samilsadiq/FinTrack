"""Daily sync: Enable Banking (FR accounts), inbox folder, then transfers, categories, recurring, FX.

Each source runs independently and is logged to `sync_runs`; one failing never blocks the others.
"""

from __future__ import annotations

import logging
import os
import shutil
import sqlite3
import sys
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from logging.handlers import RotatingFileHandler

from fintrack import pending
from fintrack.config import AccountConfig, Settings
from fintrack.db import record_balance
from fintrack.ingest import enable_banking
from fintrack.ingest.importer import import_file
from fintrack.ingest.models import IngestStats
from fintrack.ingest.pipeline import ingest
from fintrack.ingest.transfers import detect_transfers

log = logging.getLogger("fintrack.sync")
OVERLAP_DAYS = 3


class SourceSkipped(Exception):
    """Source isn't configured yet; not an error."""


class SyncAlreadyRunning(RuntimeError):
    pass


@contextmanager
def sync_lock(settings: Settings):
    """One sync at a time (a manual run and the nightly job can't overlap)."""
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    handle = open(settings.data_dir / "sync.lock", "a+")
    try:
        _lock(handle)
    except OSError:
        handle.close()
        raise SyncAlreadyRunning("another sync is already running")
    try:
        yield
    finally:
        _unlock(handle)
        handle.close()


# File locks differ by OS: fcntl on macOS/Linux, msvcrt on Windows. Both are released if the process dies.
if os.name == "nt":
    import msvcrt

    def _lock(handle) -> None:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)

    def _unlock(handle) -> None:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
else:
    import fcntl

    def _lock(handle) -> None:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def _unlock(handle) -> None:
        fcntl.flock(handle, fcntl.LOCK_UN)


def setup_logging(settings: Settings) -> None:
    """data/logs/sync.log, rotated at 1 MB (5 old files kept). Echo to the terminal only when interactive,
    so the launchd stdout/stderr files only ever hold crashes that happen before logging starts."""
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger("fintrack")
    if root.handlers:
        return
    root.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    fh = RotatingFileHandler(settings.logs_dir / "sync.log", maxBytes=1_000_000, backupCount=5, encoding="utf-8")
    fh.setFormatter(fmt)
    root.addHandler(fh)
    if sys.stderr.isatty():
        sh = logging.StreamHandler()
        sh.setFormatter(fmt)
        root.addHandler(sh)


def window_start(conn: sqlite3.Connection, source: str, backfill_days: int, today: date) -> date:
    row = conn.execute(
        "SELECT max(started_at) AS last FROM sync_runs WHERE source = ? AND status = 'ok'", (source,)
    ).fetchone()
    if row and row["last"]:
        return datetime.fromisoformat(row["last"]).date() - timedelta(days=OVERLAP_DAYS)
    return today - timedelta(days=backfill_days)


def _run(conn: sqlite3.Connection, source: str, window_from: date | None, fn) -> str:
    started = datetime.now().isoformat(timespec="seconds")
    run_id = conn.execute(
        "INSERT INTO sync_runs (source, started_at, status, window_from) VALUES (?, ?, 'running', ?)",
        (source, started, window_from.isoformat() if window_from else None),
    ).lastrowid
    conn.commit()
    status, error, stats = "ok", None, IngestStats()
    try:
        stats = fn()
    except SourceSkipped as e:
        status, error = "skipped", str(e)
        log.info("%s skipped: %s", source, e)
    except Exception as e:  # noqa: BLE001 — record any failure, keep other sources running
        status, error = "error", f"{type(e).__name__}: {e}"[:500]
        log.exception("%s failed", source)
    conn.execute(
        """UPDATE sync_runs SET finished_at = ?, status = ?, rows_new = ?, rows_duplicate = ?,
           rows_reconciled = ?, rows_skipped = ?, error = ? WHERE id = ?""",
        (datetime.now().isoformat(timespec="seconds"), status, stats.new, stats.duplicate,
         stats.reconciled, stats.skipped, error, run_id),
    )
    conn.commit()
    log.info("%s: %s new=%d dup=%d reconciled=%d skipped=%d", source, status, stats.new, stats.duplicate,
             stats.reconciled, stats.skipped)
    return status


def sync_enable_banking(conn, settings: Settings, accounts: list[AccountConfig], since: date) -> IngestStats:
    if not (settings.enable_banking_app_id and settings.enable_banking_key_path):
        raise SourceSkipped("ENABLE_BANKING_APP_ID / ENABLE_BANKING_KEY_PATH not set")
    linked = []
    for a in accounts:
        row = conn.execute("SELECT id, external_id FROM accounts WHERE key = ?", (a.key,)).fetchone()
        if row and row["external_id"]:
            linked.append((a, row["id"], row["external_id"]))
    if not linked:
        raise SourceSkipped("no accounts linked yet (run `fintrack eb-link --account <key>`)")
    client = enable_banking.EnableBankingClient(settings.enable_banking_app_id, settings.enable_banking_key_path)
    stats = IngestStats()
    errors = []
    for account, account_id, uid in linked:
        try:
            parsed = enable_banking.parse_transactions(client.transactions(uid, since), account.currency)
            stats += ingest(conn, account_id, account.key, "enable_banking", parsed.transactions)
            stats.skipped += len(parsed.skipped)
            pending.save_account(settings, account.key, parsed.pending)
            bal = enable_banking.pick_balance(client.balances(uid), account.currency)
            if bal:
                with conn:
                    record_balance(conn, account_id, bal[0].isoformat(), bal[1], "enable_banking")
        except Exception as e:  # noqa: BLE001
            log.exception("enable_banking %s failed", account.key)
            errors.append(f"{account.key}: {type(e).__name__}: {e}")
    if errors:
        raise RuntimeError("; ".join(errors))
    return stats


def sync_inbox(conn, settings: Settings, accounts: list[AccountConfig]) -> IngestStats:
    """Import files from data/inbox/<account key>/ and move them to data/inbox/processed/."""
    stats = IngestStats()
    found = False
    for account in accounts:
        folder = settings.inbox_dir / account.key
        folder.mkdir(parents=True, exist_ok=True)
        for path in sorted(p for p in folder.iterdir() if p.is_file() and not p.name.startswith(".")):
            found = True
            file_stats, skipped = import_file(conn, account, path)
            stats += file_stats
            for reason in skipped:
                log.info("inbox %s skipped: %s", path.name, reason)
            dest = settings.inbox_dir / "processed" / account.key
            dest.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            shutil.move(str(path), dest / f"{stamp}-{path.name}")
    if not found:
        raise SourceSkipped("inbox empty")
    return stats


def run_sync(conn, settings: Settings, accounts: list[AccountConfig], only: str | None = None,
             today: date | None = None) -> dict[str, str]:
    today = today or date.today()
    results: dict[str, str] = {}
    if only in (None, "enable_banking"):
        since_eb = window_start(conn, "enable_banking", settings.sync_backfill_days, today)
        results["enable_banking"] = _run(
            conn, "enable_banking", since_eb, lambda: sync_enable_banking(conn, settings, accounts, since_eb)
        )
    if only in (None, "inbox"):
        results["inbox"] = _run(conn, "inbox", None, lambda: sync_inbox(conn, settings, accounts))
    marked = detect_transfers(conn, {a.key: a for a in accounts})
    log.info("transfers marked: %d", marked)
    run_categorize(conn, settings)
    if only in (None, "splitwise"):
        # Splitwise runs after the banks so their new payments can be matched. Expenses are often added
        # days late, so it looks back a month past the last successful run.
        since_sw = window_start(conn, "splitwise", settings.sync_backfill_days, today) - timedelta(days=30)
        results["splitwise"] = _run(conn, "splitwise", since_sw, lambda: sync_splitwise(conn, settings, since_sw, today))
    run_recurring(conn)
    if only is None:
        results["fx"] = _run(conn, "fx", None, lambda: sync_fx(conn, settings, today))
    return results


def run_recurring(conn) -> tuple[int, int]:
    from fintrack.cashflow.recurring import detect_recurring

    new, updated = detect_recurring(conn)
    log.info("recurring patterns: new=%d updated=%d", new, updated)
    return new, updated


def sync_splitwise(conn, settings: Settings, since: date, today: date) -> IngestStats:
    from fintrack import splitwise

    if not settings.splitwise_api_key:
        raise SourceSkipped("SPLITWISE_API_KEY not set")
    return splitwise.sync(conn, settings.splitwise_api_key, since, today)


def sync_fx(conn, settings: Settings, today: date) -> IngestStats:
    from fintrack.cashflow.fx import update_rates

    if not settings.fx_api_url:
        raise SourceSkipped("FX_API_URL not set")
    return IngestStats(new=update_rates(conn, settings.reporting_currency, today, settings.fx_api_url))


def run_categorize(conn, settings: Settings):
    """Categorize after every import. A failing LLM setup falls back to rules + corrections only."""
    from fintrack.categorize.engine import categorize
    from fintrack.categorize.llm import make_llm

    try:
        llm = make_llm(settings)
    except Exception as e:  # noqa: BLE001
        log.warning("LLM fallback unavailable (%s); using rules and corrections only", e)
        llm = None
    stats = categorize(conn, llm=llm)
    log.info("categorized: user=%d rule=%d llm=%d uncategorized=%d changed=%d",
             stats.user, stats.rule, stats.llm, stats.none, stats.changed)
    return stats
