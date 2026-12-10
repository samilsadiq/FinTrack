"""fintrack command line.

  fintrack init                         create data folders, database, accounts.toml
  fintrack import FILE --account KEY    import a statement (CSV/XLS/PDF) or Enable Banking .json
  fintrack sync [--only SOURCE]         run the daily sync (enable_banking, inbox)
  fintrack status                       accounts, balances, recent sync runs
  fintrack eb-link --account KEY        link a French account through Enable Banking
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from fintrack.config import PROJECT_ROOT, load_accounts, load_settings
from fintrack.db import connect, init_db, upsert_accounts
from fintrack.ingest.importer import import_file
from fintrack.ingest.transfers import detect_transfers
from fintrack.sync import run_categorize, run_recurring, run_sync, setup_logging


def _fmt(minor: int | None, currency: str) -> str:
    return "—" if minor is None else f"{minor / 100:,.2f} {currency}"


def _open(settings):
    if not settings.accounts_path.exists():
        sys.exit(f"{settings.accounts_path} not found. Run `fintrack init` first.")
    accounts = load_accounts(settings.accounts_path)
    conn = connect(settings.db_path)
    init_db(conn)
    upsert_accounts(conn, accounts)
    return conn, accounts


def cmd_init(settings, _args) -> None:
    for d in (settings.data_dir, settings.logs_dir, settings.secrets_dir, settings.inbox_dir / "processed"):
        d.mkdir(parents=True, exist_ok=True)
    settings.data_dir.chmod(0o700)      # your financial data: readable by you only
    settings.secrets_dir.chmod(0o700)
    if not settings.accounts_path.exists():
        shutil.copy(PROJECT_ROOT / "accounts.example.toml", settings.accounts_path)
        print(f"Created {settings.accounts_path} — review it, then run `fintrack init` again.")
    conn, accounts = _open(settings)
    for a in accounts:
        (settings.inbox_dir / a.key).mkdir(parents=True, exist_ok=True)
    print(f"Database ready at {settings.db_path} with {len(accounts)} accounts: {', '.join(a.key for a in accounts)}")


def cmd_import(settings, args) -> None:
    conn, accounts = _open(settings)
    by_key = {a.key: a for a in accounts}
    if args.account not in by_key:
        sys.exit(f"Unknown account '{args.account}'. Known: {', '.join(by_key)}")
    total_new = total_dup = total_rec = total_skip = 0
    for f in args.files:
        stats, skipped = import_file(conn, by_key[args.account], Path(f))
        total_new += stats.new
        total_dup += stats.duplicate
        total_rec += stats.reconciled
        total_skip += stats.skipped
        for reason in skipped:
            print(f"  skipped: {reason}")
    marked = detect_transfers(conn, by_key)
    cat = run_categorize(conn, settings)
    run_recurring(conn)
    print(f"{args.account}: new={total_new} duplicate={total_dup} reconciled={total_rec} "
          f"skipped={total_skip} transfers_marked={marked} uncategorized={cat.none}")


def cmd_sync(settings, args) -> None:
    from fintrack.sync import SyncAlreadyRunning, sync_lock

    setup_logging(settings)
    conn, accounts = _open(settings)
    try:
        with sync_lock(settings):
            results = run_sync(conn, settings, accounts, only=args.only)
    except SyncAlreadyRunning:
        print("Another sync is already running; skipping.")
        return
    print(" ".join(f"{k}={v}" for k, v in results.items()))
    if "error" in results.values():
        sys.exit(1)


def cmd_status(settings, _args) -> None:
    conn, _ = _open(settings)
    from fintrack.cashflow.summary import current_balances

    balances = {b.key: b for b in current_balances(conn)}
    print("Accounts")
    for a in conn.execute(
        """SELECT a.key, a.currency, count(t.id) AS n, min(t.posted_date) AS first, max(t.posted_date) AS last,
                  sum(t.needs_review) AS review, a.external_id
           FROM accounts a LEFT JOIN transactions t ON t.account_id = a.id GROUP BY a.id ORDER BY a.id"""
    ):
        b = balances[a["key"]]
        anchor = f"bank-reported {b.snapshot_date} ({b.snapshot_source})" if b.snapshot_date else "from opening balance"
        bal_s = f"{_fmt(b.balance_minor, a['currency'])} [{anchor}]"
        linked = " · EB linked" if a["external_id"] else ""
        print(f"  {a['key']:<8} {a['n']:>5} txns  {a['first'] or '':>10} → {a['last'] or '':<10}  "
              f"review={a['review'] or 0}  balance {bal_s}{linked}")
    breakdown = {r["category_source"]: r["n"] for r in conn.execute(
        "SELECT category_source, count(*) AS n FROM transactions WHERE is_transfer = 0 GROUP BY category_source")}
    transfers = conn.execute("SELECT count(*) FROM transactions WHERE is_transfer = 1").fetchone()[0]
    print(f"Categories  by correction={breakdown.get('user', 0)} by rule={breakdown.get('rule', 0)} "
          f"by LLM={breakdown.get('llm', 0)} uncategorized={breakdown.get('none', 0)} transfers={transfers}")
    print("Recent sync runs")
    for r in conn.execute("SELECT * FROM sync_runs ORDER BY id DESC LIMIT 8"):
        print(f"  {r['started_at']}  {r['source']:<15} {r['status']:<8} new={r['rows_new']} dup={r['rows_duplicate']} "
              f"rec={r['rows_reconciled']} skip={r['rows_skipped']} {r['error'] or ''}")


def cmd_categorize(settings, args) -> None:
    from fintrack.categorize.engine import refresh_merchants

    setup_logging(settings)
    conn, _ = _open(settings)
    if args.refresh_merchants:
        print(f"merchant names updated: {refresh_merchants(conn)}")
    stats = run_categorize(conn, settings)
    print(f"by correction={stats.user} by rule={stats.rule} by LLM={stats.llm} "
          f"uncategorized={stats.none} changed={stats.changed}")


def cmd_txns(settings, args) -> None:
    conn, _ = _open(settings)
    where = ["1 = 1"]
    params: list = []
    if args.uncategorized:
        where.append("t.category_id IS NULL AND t.is_transfer = 0")
    if args.account:
        where.append("a.key = ?")
        params.append(args.account)
    if args.search:
        where.append("(t.description_raw LIKE ? OR t.merchant LIKE ?)")
        params += [f"%{args.search}%"] * 2
    rows = conn.execute(
        f"""SELECT t.id, a.key, t.posted_date, t.amount_minor, t.currency, t.merchant,
                   coalesce(c.name, '—') AS category, t.category_source
            FROM transactions t JOIN accounts a ON a.id = t.account_id
            LEFT JOIN categories c ON c.id = t.category_id
            WHERE {' AND '.join(where)} ORDER BY t.posted_date DESC, t.id DESC LIMIT ?""",
        (*params, args.limit),
    ).fetchall()
    for r in rows:
        print(f"{r['id']:>6}  {r['key']:<8} {r['posted_date']}  {_fmt(r['amount_minor'], r['currency']):>16}  "
              f"{(r['merchant'] or '')[:28]:<28}  {r['category']} ({r['category_source']})")


def cmd_set_category(settings, args) -> None:
    from fintrack.categorize.engine import set_category

    conn, _ = _open(settings)
    n = set_category(conn, args.txn_id, args.category, remember=not args.only_this)
    scope = "this transaction only" if args.only_this else "remembered for this merchant"
    print(f"Set '{args.category}' on {n} transaction(s) ({scope}).")


def cmd_forget(settings, args) -> None:
    from fintrack.categorize.engine import forget_merchant

    conn, _ = _open(settings)
    if forget_merchant(conn, args.merchant):
        run_categorize(conn, settings)
        print(f"Forgot the correction for '{args.merchant}' and re-ran categorization.")
    else:
        print(f"No remembered correction for '{args.merchant}'.")


def cmd_categories(settings, _args) -> None:
    conn, _ = _open(settings)
    for r in conn.execute("SELECT name, kind FROM categories ORDER BY kind, name"):
        print(f"  {r['kind']:<10} {r['name']}")


def cmd_rules(settings, args) -> None:
    from fintrack.categorize.rules import add_rule

    conn, _ = _open(settings)
    if args.rules_cmd == "add":
        account_id = None
        if args.account:
            account_id = conn.execute("SELECT id FROM accounts WHERE key = ?", (args.account,)).fetchone()["id"]
        rule_id = add_rule(
            conn, args.pattern, args.category, match_type=args.match, field=args.field, priority=args.priority,
            amount_min_minor=1 if args.credit_only else None, amount_max_minor=-1 if args.debit_only else None,
            account_id=account_id,
        )
        print(f"Added rule {rule_id}. Run `fintrack categorize` to apply it to existing transactions.")
    elif args.rules_cmd == "remove":
        with conn:
            n = conn.execute("UPDATE rules SET active = 0 WHERE id = ?", (args.rule_id,)).rowcount
        print("Rule disabled." if n else "No such rule.")
    else:
        for r in conn.execute(
            """SELECT r.id, r.priority, r.field, r.match_type, r.pattern, r.amount_min_minor, r.amount_max_minor,
                      c.name AS category FROM rules r JOIN categories c ON c.id = r.category_id
               WHERE r.active = 1 ORDER BY r.priority, r.id"""
        ):
            sign = " (in)" if r["amount_min_minor"] == 1 else " (out)" if r["amount_max_minor"] == -1 else ""
            print(f"{r['id']:>4}  p{r['priority']:<4} {r['match_type']:<8} {r['field']:<11} "
                  f"{r['pattern'][:30]:<30} -> {r['category']}{sign}")


def _rates_or_exit(conn, settings):
    from fintrack.cashflow.fx import RateTable

    rates = RateTable(conn)
    currencies = {r[0] for r in conn.execute("SELECT DISTINCT currency FROM accounts")}
    missing = [c for c in currencies | {settings.reporting_currency} if not rates.has(c)]
    if missing:
        sys.exit(f"No exchange rates for {', '.join(missing)} yet. Run `fintrack fx-update` first.")
    return rates


def cmd_cashflow(settings, args) -> None:
    from datetime import date

    from fintrack.cashflow.summary import monthly_cashflow, month_list

    conn, _ = _open(settings)
    today = date.fromisoformat(args.today) if args.today else date.today()
    months = month_list(today, args.months)
    combined = settings.reporting_currency if args.combined else None
    rates = _rates_or_exit(conn, settings) if combined else None
    flows = monthly_cashflow(conn, months, combined_currency=combined, rates=rates)
    print(f"{'month':<8} {'cur':<4} {'income':>14} {'expenses':>14} {'invested':>12} {'net':>14}")
    for f in flows:
        print(f"{f.month:<8} {f.currency:<4} {f.income / 100:>14,.2f} {f.expenses / 100:>14,.2f} "
              f"{f.investments / 100:>12,.2f} {f.net / 100:>14,.2f}")


def cmd_recurring(settings, args) -> None:
    from fintrack.cashflow.recurring import set_status

    conn, accounts = _open(settings)
    if args.action == "add":
        from datetime import date as _date

        from fintrack.cashflow.recurring import add_manual
        from fintrack.ingest.amounts import parse_decimal, to_minor

        account = next((a for a in accounts if a.key == args.account), None)
        if account is None:
            sys.exit(f"--account must be one of: {', '.join(a.key for a in accounts)}")
        if not args.name or args.amount is None or not args.next:
            sys.exit("recurring add needs --account, --name, --amount (negative = money out) and --next YYYY-MM-DD")
        cat_id = None
        if args.category:
            row = conn.execute("SELECT id FROM categories WHERE name = ?", (args.category,)).fetchone()
            if row is None:
                sys.exit(f"Unknown category '{args.category}'. See `fintrack categories`.")
            cat_id = row["id"]
        account_id = conn.execute("SELECT id FROM accounts WHERE key = ?", (account.key,)).fetchone()["id"]
        amount = to_minor(parse_decimal(args.amount), account.currency)
        rec_id = add_manual(conn, account_id, args.name, amount, account.currency, args.every,
                            _date.fromisoformat(args.next), cat_id)
        print(f"Added recurring item {rec_id}: {args.name} {_fmt(amount, account.currency)} {args.every}, "
              f"next {args.next} ({account.name}).")
        return
    if args.action == "remove":
        from fintrack.cashflow.recurring import remove

        print("Removed." if remove(conn, args.id) else "No such recurring item.")
        return
    if args.action in ("confirm", "ignore", "reset"):
        status = {"confirm": "confirmed", "ignore": "ignored", "reset": "detected"}[args.action]
        print("Updated." if set_status(conn, args.id, status) else "No such recurring item.")
        return
    run_recurring(conn)
    for r in conn.execute(
        """SELECT r.*, a.key, c.name AS category FROM recurring r JOIN accounts a ON a.id = r.account_id
           LEFT JOIN categories c ON c.id = r.category_id ORDER BY r.status = 'ignored', a.id, r.next_due"""
    ):
        print(f"{r['id']:>4}  {r['key']:<8} {r['merchant'].title()[:26]:<26} {r['cadence']:<9} "
              f"{_fmt(r['expected_amount_minor'], r['currency']):>16}  next {r['next_due']}  "
              f"{r['status']:<9} {r['category'] or ''}")


def cmd_forecast(settings, args) -> None:
    from datetime import date

    from fintrack.cashflow.forecast import combined_forecast, forecast_all

    conn, _ = _open(settings)
    run_recurring(conn)
    today = date.fromisoformat(args.today) if args.today else date.today()
    forecasts = forecast_all(conn, today, args.days)
    for f in forecasts:
        low_day, low = f.lowest
        print(f"{f.key:<8} now {_fmt(f.start_balance, f.currency):>16} -> {f.points[-1][0]} "
              f"{_fmt(f.end_balance, f.currency):>16}   lowest {_fmt(low, f.currency)} on {low_day}   "
              f"discretionary {_fmt(f.daily_discretionary, f.currency)}/day")
        for e in f.events:
            flag = " (overdue)" if e.overdue else ""
            print(f"           {e.due}  {e.merchant.title()[:28]:<28} {_fmt(e.amount_minor, e.currency):>16}{flag}")
    from fintrack.cashflow.fx import RateTable

    rates = RateTable(conn)
    if all(rates.has(f.currency) for f in forecasts) and rates.has(settings.reporting_currency):
        total = combined_forecast(forecasts, settings.reporting_currency, rates, today)
        print(f"combined now {_fmt(total[0][1], settings.reporting_currency)} -> "
              f"{_fmt(total[-1][1], settings.reporting_currency)} (at today's rates)")
    else:
        print("combined view: run `fintrack fx-update` to fetch exchange rates")


def cmd_fx_update(settings, _args) -> None:
    from datetime import date

    from fintrack.cashflow.fx import update_rates

    conn, _ = _open(settings)
    n = update_rates(conn, settings.reporting_currency, date.today(), settings.fx_api_url)
    print(f"Stored {n} exchange rates.")


def _parse_time(text: str) -> tuple[int, int]:
    try:
        hour, minute = (int(x) for x in text.split(":"))
    except ValueError:
        sys.exit("--at must look like 23:30")
    return hour, minute


def cmd_schedule(settings, args) -> None:
    from fintrack import schedule
    from fintrack.reports import sync_status

    if sys.platform != "darwin":
        sys.exit("The nightly schedule is macOS-only. Sync by opening the dashboard shortcut or pressing "
                 "Refresh now, or run `uv run fintrack sync`.")

    hour, minute = _parse_time(args.at)
    if args.action == "show":
        sys.stdout.write(schedule.render_plist(PROJECT_ROOT, schedule.uv_path(), settings.logs_dir, hour, minute).decode())
        print(f"\n# would be written to {schedule.plist_path()}")
    elif args.action == "install":
        path = schedule.install(settings, hour, minute)
        print(f"Nightly sync enabled at {hour:02d}:{minute:02d}. LaunchAgent: {path}")
        print(f"Logs: {settings.logs_dir}/sync.log (and launchd.*.log)")
    elif args.action == "uninstall":
        print("Nightly sync disabled and removed." if schedule.uninstall() else "Nightly sync was not installed.")
    elif args.action == "run-now":
        schedule.run_now()
        print(f"Started. Follow it with: tail -f '{settings.logs_dir}/sync.log'")
    else:
        info = schedule.status()
        if not info["installed"]:
            print("Nightly sync: not installed (enable with `uv run fintrack schedule install`).")
        else:
            state = "loaded" if info["loaded"] else "NOT loaded (run install again)"
            print(f"Nightly sync: installed, {state}, runs daily at {info['time']}")
            if info["runs"] is not None:
                print(f"  launchd runs since login: {info['runs']}, last exit code: {info['last_exit']}")
        if not settings.accounts_path.exists():
            print("Last successful sync: never (run `uv run fintrack init` first)")
            return
        conn, _ = _open(settings)
        s = sync_status(conn)
        print(f"Last successful sync: {s.last_success or 'never'}")
        for source, error in s.failing_sources:
            print(f"  latest {source} run failed: {error}")


def cmd_eb_link(settings, args) -> None:
    from fintrack.ingest.enable_banking import EnableBankingClient

    conn, accounts = _open(settings)
    account = next((a for a in accounts if a.key == args.account), None)
    if account is None or not account.enable_banking_aspsp:
        sys.exit(f"Account '{args.account}' has no enable_banking_aspsp in accounts.toml")
    if not (settings.enable_banking_app_id and settings.enable_banking_key_path):
        sys.exit("Set ENABLE_BANKING_APP_ID and ENABLE_BANKING_KEY_PATH in .env first.")
    from fintrack.ingest.enable_banking import consent_days, find_aspsp

    client = EnableBankingClient(settings.enable_banking_app_id, settings.enable_banking_key_path)
    if args.pick is not None and not args.callback:
        _eb_finish(settings, conn, account, *_eb_load_pending(settings, account.key), choice=args.pick)
        return
    country = account.enable_banking_country or account.country
    aspsp = find_aspsp(client.aspsps(country), account.enable_banking_aspsp)
    if aspsp is None:
        sys.exit(f"'{account.enable_banking_aspsp}' not found among {country} banks. "
                 f"Run `fintrack eb-banks --country {country}` and copy the exact name into accounts.toml.")
    days = consent_days(aspsp, args.days)
    if days < args.days:
        print(f"{aspsp['name']} allows at most {days} days of access; requesting {days}.")
    valid_until = datetime.now(timezone.utc) + timedelta(days=days)
    if args.callback == "-":   # finish a link started with --url-only, asking for the redirect URL
        redirected = input("Paste the full https://localhost/callback?... URL, then press Enter: ").strip()
    elif args.callback:
        redirected = args.callback.strip()
    else:
        auth = client.start_auth(aspsp["name"], aspsp.get("country", country), settings.enable_banking_redirect_url,
                                 valid_until)
        if args.url_only:   # two-step linking: open this URL, then run again with --callback "<redirect URL>"
            print(auth["url"])
            return
        print(f"Open this URL, log in to {account.institution}, and approve access:\n\n  {auth['url']}\n")
        redirected = input("Paste the full URL your browser was redirected to: ").strip()
    if not redirected.startswith(settings.enable_banking_redirect_url):
        sys.exit(f"That URL doesn't start with {settings.enable_banking_redirect_url}. It probably came from the "
                 "Enable Banking Control Panel, not from this app's link. Start again with a fresh link.")
    query = parse_qs(urlparse(redirected).query)
    code = query.get("code", [None])[0]
    if not code:
        error = query.get("error", [None])[0]
        detail = query.get("error_description", [""])[0]
        if error:
            sys.exit(f"The bank returned an error instead of approving: {error} {detail}".strip()
                     + "\nRun the same command again and complete the approval in the bank's app.")
        sys.exit("No ?code= found in that URL. Copy the whole address-bar URL starting with "
                 f"{settings.enable_banking_redirect_url}?... and try again.")
    session = client.create_session(code)
    shared = session.get("accounts") or []
    status = session.get("status")
    if not shared:
        print("No accounts in the first answer; waiting up to 30 seconds for the bank to share them…")
        shared, status = client.wait_for_accounts(session)
    candidates = []
    for acc in shared:
        if isinstance(acc, str):
            candidates.append((acc, acc, None))
            continue
        iban = (acc.get("account_id") or {}).get("iban") or ""
        cur = (acc.get("currency") or "").upper() or None
        name = acc.get("name") or acc.get("product") or acc.get("details") or ""
        kind = acc.get("cash_account_type") or ""
        masked = f"…{iban[-4:]}" if iban else "no IBAN"
        candidates.append((acc.get("uid"), f"{name or 'account'} · {kind or 'type ?'} · {masked} · {cur or '?'}", cur))
    if not candidates:
        sys.exit(f"{account.institution} approved access but shared no accounts (session status: {status}). "
                 "On the bank's consent screen, make "
                 "sure an account is ticked. Note: savings accounts (e.g. Livret A) are usually NOT available through "
                 "open banking in France; only current/payment accounts are.")
    consent_until = (session.get("access") or {}).get("valid_until") or valid_until.isoformat()
    session_id = session.get("session_id")
    print(f"{account.institution} shared {len(candidates)} account(s):")
    for i, (_, label, cur) in enumerate(candidates):
        flag = "" if cur in (None, account.currency) else f"   (currency differs from {account.currency})"
        print(f"  [{i}] {label}{flag}")
    if len(candidates) == 1:
        choice = 0
    elif args.pick is not None:
        choice = args.pick
    elif args.callback:   # non-interactive: remember the session, finish with --pick N
        _eb_save_pending(settings, account.key, candidates, session_id, consent_until)
        print(f"Several accounts shared. Finish with: uv run fintrack eb-link --account {account.key} --pick N")
        return
    else:
        choice = int(input("Which one is this account? "))
    _eb_finish(settings, conn, account, candidates, session_id, consent_until, choice=choice)


def _eb_pending_path(settings, key: str) -> Path:
    return settings.secrets_dir / f"eb_pending_{key}.json"


def _eb_save_pending(settings, key, candidates, session_id, consent_until) -> None:
    import json

    settings.secrets_dir.mkdir(parents=True, exist_ok=True)
    _eb_pending_path(settings, key).write_text(json.dumps(
        {"candidates": candidates, "session_id": session_id, "consent_until": consent_until}), encoding="utf-8")


def _eb_load_pending(settings, key):
    import json

    path = _eb_pending_path(settings, key)
    if not path.exists():
        sys.exit("Nothing waiting for --pick. Link the account first (--url-only, then --callback).")
    data = json.loads(path.read_text(encoding="utf-8"))
    return [tuple(c) for c in data["candidates"]], data["session_id"], data["consent_until"]


def _eb_finish(settings, conn, account, candidates, session_id, consent_until, choice: int) -> None:
    if not 0 <= choice < len(candidates):
        sys.exit(f"--pick must be between 0 and {len(candidates) - 1}")
    uid = candidates[choice][0]
    with conn:
        conn.execute("UPDATE accounts SET external_id = ? WHERE key = ?", (uid, account.key))
        conn.execute(
            """INSERT INTO bank_consents (account_id, session_id, valid_until)
               SELECT id, ?, ? FROM accounts WHERE key = ?
               ON CONFLICT (account_id) DO UPDATE SET session_id = excluded.session_id, valid_until = excluded.valid_until""",
            (session_id, consent_until, account.key),
        )
    _eb_pending_path(settings, account.key).unlink(missing_ok=True)
    print(f"Linked {account.key} ({candidates[choice][1]}). Consent valid until {consent_until}.")


def cmd_eb_banks(settings, args) -> None:
    from fintrack.ingest.enable_banking import EnableBankingClient

    if not (settings.enable_banking_app_id and settings.enable_banking_key_path):
        sys.exit("Set ENABLE_BANKING_APP_ID and ENABLE_BANKING_KEY_PATH in .env first.")
    client = EnableBankingClient(settings.enable_banking_app_id, settings.enable_banking_key_path)
    for a in client.aspsps(args.country):
        if args.search and args.search.casefold() not in a.get("name", "").casefold():
            continue
        days = int(a.get("maximum_consent_validity") or 0) // 86400
        print(f"  {a.get('country', ''):<3} {a.get('name', '')}" + (f"   (max consent {days} days)" if days else ""))


def cmd_splitwise(settings, _args) -> None:
    from fintrack import splitwise

    conn, _ = _open(settings)
    if not settings.splitwise_api_key:
        print("Splitwise isn't set up: put SPLITWISE_API_KEY in .env, then run `uv run fintrack sync`.")
        return
    last = splitwise.last_sync(conn)
    print(f"Last Splitwise sync: {last or 'never'}")
    rows = splitwise.balances(conn)
    if not rows:
        print("All settled up with everyone.")
    for b in rows:
        who = "owes you" if b["amount_minor"] > 0 else "you owe"
        print(f"  {b['friend_name']:<24} {who:<9} {_fmt(abs(b['amount_minor']), b['currency'])}")
    print("Recent shared expenses (30 days)")
    for e in splitwise.recent_expenses(conn, days=30):
        kind = "settle-up" if e["is_payment"] else f"your share {_fmt(e['my_owed_minor'], e['currency'])}"
        link = " · matched to bank" if e["matched_txn_id"] else ""
        print(f"  {e['date']}  {e['description'][:30]:<30} {_fmt(e['cost_minor'], e['currency']):>14}  {kind}{link}")


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="fintrack", description="Personal finance tracker")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init")
    p_imp = sub.add_parser("import")
    p_imp.add_argument("files", nargs="+")
    p_imp.add_argument("--account", required=True)
    p_sync = sub.add_parser("sync")
    p_sync.add_argument("--only", choices=["enable_banking", "inbox", "splitwise"])
    sub.add_parser("splitwise", help="balances with friends and recent shared expenses (from the last sync)")
    sub.add_parser("status")
    p_eb = sub.add_parser("eb-link")
    p_eb.add_argument("--account", required=True)
    p_eb.add_argument("--days", type=int, default=180, help="consent length requested (bank may cap it)")
    p_eb.add_argument("--url-only", action="store_true", help="step 1: print the bank approval URL and exit")
    p_eb.add_argument("--callback", help="step 2: the https://localhost/callback?... URL the browser landed on")
    p_eb.add_argument("--pick", type=int, help="which shared account this is, when the bank shares several")
    p_ebb = sub.add_parser("eb-banks", help="list Enable Banking bank names")
    p_ebb.add_argument("--country", default="FR")
    p_ebb.add_argument("--search")

    p_cat = sub.add_parser("categorize", help="re-run categorization")
    p_cat.add_argument("--refresh-merchants", action="store_true", help="re-derive merchant names first")
    p_tx = sub.add_parser("txns", help="list transactions")
    p_tx.add_argument("--uncategorized", action="store_true")
    p_tx.add_argument("--account")
    p_tx.add_argument("--search")
    p_tx.add_argument("--limit", type=int, default=30)
    p_set = sub.add_parser("set-category", help="correct a transaction's category")
    p_set.add_argument("txn_id", type=int)
    p_set.add_argument("category")
    p_set.add_argument("--only-this", action="store_true", help="don't remember it for the merchant")
    p_forget = sub.add_parser("forget", help="drop a remembered merchant correction")
    p_forget.add_argument("merchant")
    sub.add_parser("categories")
    p_rules = sub.add_parser("rules")
    rules_sub = p_rules.add_subparsers(dest="rules_cmd")
    rules_sub.add_parser("list")
    p_radd = rules_sub.add_parser("add")
    p_radd.add_argument("pattern")
    p_radd.add_argument("category")
    p_radd.add_argument("--match", choices=["contains", "regex", "exact"], default="contains")
    p_radd.add_argument("--field", choices=["description", "merchant"], default="description")
    p_radd.add_argument("--priority", type=int, default=100)
    p_radd.add_argument("--account")
    sign = p_radd.add_mutually_exclusive_group()
    sign.add_argument("--credit-only", action="store_true")
    sign.add_argument("--debit-only", action="store_true")
    p_rrm = rules_sub.add_parser("remove")
    p_rrm.add_argument("rule_id", type=int)

    p_cf = sub.add_parser("cashflow", help="monthly income / expenses / net")
    p_cf.add_argument("--months", type=int, default=6)
    p_cf.add_argument("--combined", action="store_true", help="convert everything to REPORTING_CURRENCY")
    p_cf.add_argument("--today", help=argparse.SUPPRESS)
    p_rec = sub.add_parser("recurring", help="list / confirm / ignore recurring items")
    p_rec.add_argument("action", nargs="?", choices=["list", "add", "remove", "confirm", "ignore", "reset"],
                       default="list")
    p_rec.add_argument("id", nargs="?", type=int)
    p_rec.add_argument("--account", help="add: account key (icici, revolut, sg)")
    p_rec.add_argument("--name", help="add: e.g. 'Monthly allowance'")
    p_rec.add_argument("--amount", help="add: positive = money in, negative = money out")
    p_rec.add_argument("--every", default="monthly", choices=["weekly", "monthly", "quarterly", "yearly"])
    p_rec.add_argument("--next", help="add: next date, YYYY-MM-DD")
    p_rec.add_argument("--category", help="add: optional category name")
    p_fc = sub.add_parser("forecast", help="30-day balance forecast")
    p_fc.add_argument("--days", type=int, default=30)
    p_fc.add_argument("--today", help=argparse.SUPPRESS)
    sub.add_parser("fx-update", help="fetch ECB exchange rates")
    p_sched = sub.add_parser("schedule", help="nightly sync via macOS launchd")
    p_sched.add_argument("action", nargs="?", default="status",
                         choices=["status", "show", "install", "uninstall", "run-now"])
    p_sched.add_argument("--at", default="23:30", help="daily time, 24h HH:MM (default 23:30)")

    args = parser.parse_args(argv)
    if args.command == "recurring" and args.action not in ("list", "add") and args.id is None:
        parser.error("recurring remove/confirm/ignore/reset needs an id")
    settings = load_settings()
    from fintrack.ingest.enable_banking import EnableBankingError

    try:
        _dispatch(args, settings)
    except EnableBankingError as e:
        sys.exit(str(e))


def _dispatch(args, settings) -> None:
    {
        "init": cmd_init, "import": cmd_import, "sync": cmd_sync, "status": cmd_status,
        "eb-link": cmd_eb_link, "categorize": cmd_categorize,
        "txns": cmd_txns, "set-category": cmd_set_category, "forget": cmd_forget,
        "categories": cmd_categories, "rules": cmd_rules, "cashflow": cmd_cashflow,
        "recurring": cmd_recurring, "forecast": cmd_forecast, "fx-update": cmd_fx_update,
        "schedule": cmd_schedule, "eb-banks": cmd_eb_banks, "splitwise": cmd_splitwise,
    }[args.command](settings, args)


if __name__ == "__main__":
    main()
