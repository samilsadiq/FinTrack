from datetime import date, datetime, timedelta

import streamlit as st
from common import ago, get_db, money, page_css, rates_or_none, signed_money

from fintrack.cashflow.summary import current_balances, month_list, monthly_cashflow
from fintrack.reports import attention_counts, consent_warnings, sync_status

conn, settings, accounts = get_db()
page_css()
today = date.today()
st.title("Overview")

# --- sync health ---
status = sync_status(conn)
if status.last_success:
    st.caption(f"Last successful sync: {status.last_success:%d %b %Y, %H:%M} ({ago(status.last_success)})")
    if datetime.now() - status.last_success > timedelta(hours=36):
        st.warning(f"No successful sync since {status.last_success:%d %b, %H:%M}. Press **Refresh now** in the "
                   "sidebar; if it keeps failing, see data/logs/sync.log.", icon=":material/schedule:")
else:
    st.caption("No successful sync yet. Run `uv run fintrack sync` or import a statement.")
for source, error in status.failing_sources:
    st.warning(f"The latest **{source}** sync failed: {error}", icon=":material/error:")
for name, until in consent_warnings(conn, today):
    st.warning(f"Bank access for **{name}** expires on {until:%d %b %Y}. Re-link it with `fintrack eb-link`.",
               icon=":material/key:")
attention = attention_counts(conn)
if attention["uncategorized"] or attention["needs_review"]:
    parts = []
    if attention["uncategorized"]:
        parts.append(f"{attention['uncategorized']} uncategorized")
    if attention["needs_review"]:
        parts.append(f"{attention['needs_review']} flagged for review")
    st.info(" · ".join(parts) + " transaction(s).", icon=":material/info:")
    st.page_link("views/transactions.py", label="Review transactions", icon=":material/arrow_forward:")

# --- balances ---
balances = current_balances(conn, today)
rates = rates_or_none(conn)
if rates is not None:
    total = sum(rates.convert(b.balance_minor, b.currency, settings.reporting_currency, today) for b in balances)
    st.markdown(
        f"<div class='hero-label'>Total across accounts</div>"
        f"<div class='hero'>{money(total, settings.reporting_currency)}</div>"
        f"<div class='hero-sub'>converted at today's ECB rates</div>",
        unsafe_allow_html=True,
    )
cols = st.columns(len(balances))
for col, b in zip(cols, balances):
    anchor = f"Bank-reported {b.snapshot_date:%d %b} + later transactions" if b.snapshot_date else "Opening balance + transactions"
    col.metric(b.name, money(b.balance_minor, b.currency), help=anchor, border=True)

# --- this month vs last month, per currency ---
this_m, last_m = month_list(today, 2)[::-1]
flows = {(f.month, f.currency): f for f in monthly_cashflow(conn, [last_m, this_m])}
for currency in sorted({a.currency for a in accounts}):
    now = flows.get((this_m, currency))
    before = flows.get((last_m, currency))
    if now is None:
        continue
    st.subheader(f"This month · {currency}")
    st.caption(f"{today:%B %Y} so far, compared with all of last month. Transfers between your accounts excluded.")
    c1, c2, c3 = st.columns(3)
    c1.metric("Income", money(now.income, currency),
              signed_money(now.income - before.income, currency) if before else None, border=True)
    c2.metric("Spending", money(now.expenses, currency),
              signed_money(now.expenses - before.expenses, currency) if before else None,
              delta_color="inverse", border=True)
    c3.metric("Net", money(now.net, currency),
              signed_money(now.net - before.net, currency) if before else None, border=True)
