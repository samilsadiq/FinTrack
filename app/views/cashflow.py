from datetime import date, datetime
from decimal import Decimal

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from common import (
    currency_picker, data_months, get_db, money, month_label, palette, rates_or_none, show, style, table,
)

from fintrack.cashflow.forecast import combined_forecast, forecast_all
from fintrack.cashflow.recurring import (
    add_manual, advance, detect_recurring, remove, set_status, upcoming, update_item,
)
from fintrack.cashflow.summary import month_list, monthly_cashflow
from fintrack.ingest.amounts import to_minor

conn, settings, accounts = get_db()
pal = palette()
today = date.today()
st.title("Cash flow")

# --- 12-month trend ---
currency, combined = currency_picker(conn, settings, key="cf_cur")
rates = rates_or_none(conn) if combined else None
have = set(data_months(conn))
months = month_list(today, 12)  # always 12 slots, so bars keep a sane width with little history
flows = [f for f in monthly_cashflow(conn, months, combined_currency=currency if combined else None, rates=rates)
         if f.currency == currency]
first_month = min(have) if have else None


def val(f, attr):
    """None (a gap) for months before any data, rather than a misleading zero."""
    return None if first_month is None or f.month < first_month else getattr(f, attr) / 100

st.subheader("Income vs spending")
st.caption("Monthly totals, transfers between your own accounts excluded"
           + (" · converted at each transaction's ECB rate" if combined else "") + ".")
if not flows or first_month is None:
    st.info("No transactions yet.")
else:
    labels = [datetime.strptime(f.month, "%Y-%m").strftime("%b %y") for f in flows]
    fig = go.Figure()
    fig.add_bar(x=labels, y=[val(f, "income") for f in flows], name="Income", marker_color=pal.s1,
                customdata=[money(f.income, currency) for f in flows], hovertemplate="Income %{customdata}<extra></extra>")
    fig.add_bar(x=labels, y=[val(f, "expenses") for f in flows], name="Spending", marker_color=pal.s2,
                customdata=[money(f.expenses, currency) for f in flows], hovertemplate="Spending %{customdata}<extra></extra>")
    fig.add_scatter(x=labels, y=[val(f, "net") for f in flows], name="Net", mode="lines+markers",
                    line=dict(color=pal.ink, width=2), marker=dict(size=9, color=pal.ink, line=dict(color=pal.surface, width=2)),
                    customdata=[money(f.net, currency) for f in flows], hovertemplate="Net %{customdata}<extra></extra>")
    fig.update_layout(barmode="group", bargap=0.35, bargroupgap=0.1, hovermode="x unified")
    style(fig, pal, height=360, currency=currency, value_axis="y")
    show(fig)
    shown = [f for f in flows if f.month >= first_month]
    table(pd.DataFrame({"Month": [month_label(f.month) for f in shown],
                        "Income": [money(f.income, currency, 2) for f in shown],
                        "Spending": [money(f.expenses, currency, 2) for f in shown],
                        "Invested": [money(f.investments, currency, 2) for f in shown],
                        "Net": [money(f.net, currency, 2) for f in shown]}))

# --- forecast ---
detect_recurring(conn)
st.subheader("Next 30 days")
st.caption("Current balance + expected recurring items + average day-to-day spending (last 90 days). "
           "Irregular income is not projected.")
forecasts = forecast_all(conn, today, 30)


def lowest(points):
    return min(points, key=lambda p: (p[1], p[0]))


def forecast_chart(points, currency_code, title):
    low_day, low = lowest(points)
    end_day, end = points[-1]
    values = [p[1] / 100 for p in points]
    pad = (max(values) - min(values)) * 0.15 or abs(max(values)) * 0.05 or 1
    fig = go.Figure(go.Scatter(
        x=[p[0] for p in points], y=values, mode="lines", line=dict(color=pal.s1, width=2),
        customdata=[money(p[1], currency_code) for p in points], hovertemplate="%{x|%d %b}: %{customdata}<extra></extra>",
    ))
    # Lowest point: marker only (value in the caption); end point: marker + value label
    fig.add_scatter(x=[low_day], y=[low / 100], mode="markers", hoverinfo="skip",
                    marker=dict(size=9, color=pal.surface, line=dict(color=pal.s1, width=2)))
    fig.add_scatter(x=[end_day], y=[end / 100], mode="markers+text", hoverinfo="skip", cliponaxis=False,
                    marker=dict(size=9, color=pal.s1, line=dict(color=pal.surface, width=2)),
                    text=[money(end, currency_code)], textposition="top left", textfont=dict(color=pal.ink2, size=12))
    fig.update_layout(title=dict(text=title, font=dict(size=14, color=pal.ink), x=0, y=0.98), hovermode="x")
    style(fig, pal, height=250, currency=currency_code, value_axis="y", legend=False)
    fig.update_layout(margin=dict(l=4, r=12, t=40, b=4))
    fig.update_xaxes(tickformat="%d %b", nticks=4)
    fig.update_yaxes(tickformat=",.0f", range=[min(values) - pad, max(values) + pad], nticks=5)
    return fig


def caption(points, currency_code, extra=""):
    low_day, low = lowest(points)
    st.caption(f"○ Lowest {money(low, currency_code)} on {low_day:%d %b} · in 30 days {money(points[-1][1], currency_code)}"
               + (f" · {extra}" if extra else ""))


currencies = {f.currency for f in forecasts}
all_rates = rates_or_none(conn) if len(currencies) > 1 else None
can_combine = len(forecasts) > 1 and (len(currencies) == 1 or all_rates is not None)
views = ["Combined", "By account"] if can_combine else ["By account"]
fc_view = st.segmented_control("View", views, default=views[0], key="fc_view") or views[0]

if fc_view == "Combined":
    total_cur = next(iter(currencies)) if len(currencies) == 1 else settings.reporting_currency
    total = combined_forecast(forecasts, total_cur, all_rates, today)
    title = "All accounts" + ("" if len(currencies) == 1 else f" in {total_cur} (today's rates)")
    show(forecast_chart(total, total_cur, title))
    per_day = sum(-f.daily_discretionary for f in forecasts if f.currency == total_cur)
    low_day, low = lowest(total)
    split = ", ".join(f"{f.name} {money(f.end_balance, f.currency)}" for f in forecasts)
    st.caption(f"○ Lowest {money(low, total_cur)} on {low_day:%d %b} · in 30 days {money(total[-1][1], total_cur)} "
               f"({split})" + (f" · day-to-day spending ≈ {money(per_day, total_cur)}/day" if len(currencies) == 1 else ""))
    below = [f.name for f in forecasts if min(b for _, b in f.points) < 0]
    if below:
        st.warning(f"{' and '.join(below)} is projected to go below zero; switch to **By account** to see when.",
                   icon=":material/warning:")
else:
    cols = st.columns(len(forecasts)) if forecasts else []
    for col, f in zip(cols, forecasts):
        with col:
            show(forecast_chart(f.points, f.currency, f.name))
            caption(f.points, f.currency, f"day-to-day spending ≈ {money(-f.daily_discretionary, f.currency)}/day")

events = upcoming(conn, today, 30)
names = {r["id"]: r["name"] for r in conn.execute("SELECT id, name FROM accounts")}
if events:
    table(pd.DataFrame({
        "Due": [e.due.strftime("%d %b") + (" (overdue)" if e.overdue else "") for e in events],
        "Account": [names[e.account_id] for e in events],
        "What": [e.merchant.title() for e in events],
        "Amount": [money(e.amount_minor, e.currency, 2) for e in events],
    }), label=f"Expected recurring items ({len(events)})")

# --- recurring items ---
st.subheader("Recurring items")
st.caption("Detected automatically (3+ regular occurrences) or added by you. **Edit any cell** (name, amount, how "
           "often, next date, category) and press **Save changes**; an edited item becomes yours and detection won't "
           "overwrite it. Amounts: positive = money in, negative = money out. Set **ignored** to drop one from the "
           "forecast.")
rows = conn.execute(
    """SELECT r.id, a.name AS account, r.merchant, r.cadence, r.expected_amount_minor, r.currency, r.next_due,
              r.status, r.last_seen, c.name AS category
       FROM recurring r JOIN accounts a ON a.id = r.account_id LEFT JOIN categories c ON c.id = r.category_id
       ORDER BY r.status = 'ignored', a.id, r.next_due"""
).fetchall()
all_categories = [r[0] for r in conn.execute("SELECT name FROM categories ORDER BY kind, name")]


def next_date(r) -> str:
    due = date.fromisoformat(r["next_due"])
    if r["last_seen"] is None:  # added by hand: show the upcoming date, not a past one
        while due < today:
            due = advance(due, r["cadence"])
    return due.isoformat()


if not rows:
    st.info("Nothing recurring yet. Items are detected after 3 regular occurrences, or add one below.")
else:
    df = pd.DataFrame({
        "id": [r["id"] for r in rows],
        "Account": [r["account"] for r in rows],
        "What": [r["merchant"].title() for r in rows],
        "Amount": [r["expected_amount_minor"] / 100 for r in rows],
        "Cur": [r["currency"] for r in rows],
        "Every": [r["cadence"] for r in rows],
        "Next": [date.fromisoformat(next_date(r)) for r in rows],
        "Category": [r["category"] for r in rows],
        "Source": ["yours" if r["last_seen"] is None else "detected" for r in rows],
        "Status": [r["status"] for r in rows],
    })
    version = st.session_state.setdefault("recurring_editor_v", 0)
    edited = st.data_editor(
        df, hide_index=True, width="stretch", key=f"recurring_editor_{version}",
        column_config={
            "id": None,
            "Amount": st.column_config.NumberColumn(format="%.2f", help="positive = money in, negative = money out"),
            "Every": st.column_config.SelectboxColumn(options=["weekly", "monthly", "quarterly", "yearly"], required=True),
            "Next": st.column_config.DateColumn(format="DD/MM/YYYY", required=True),
            "Category": st.column_config.SelectboxColumn(options=all_categories),
            "Status": st.column_config.SelectboxColumn(options=["detected", "confirmed", "ignored"], required=True),
        },
        disabled=["Account", "Cur", "Source"],
    )
    fields = ["What", "Amount", "Every", "Next", "Category"]
    status_only, full = [], []
    for (_, before), (_, after) in zip(df.iterrows(), edited.iterrows()):
        if any(str(before[f]) != str(after[f]) for f in fields):
            full.append(after)
        elif before["Status"] != after["Status"]:
            status_only.append(after)
    if full or status_only:
        st.write(f"{len(full) + len(status_only)} unsaved change(s).")
        if st.button("Save changes", type="primary", key="save_recurring"):
            errors = []
            for row in status_only:
                set_status(conn, int(row["id"]), row["Status"])
            for row in full:
                try:
                    cat_id = None
                    if isinstance(row["Category"], str) and row["Category"]:
                        cat_id = conn.execute("SELECT id FROM categories WHERE name = ?", (row["Category"],)).fetchone()[0]
                    update_item(conn, int(row["id"]), name=str(row["What"]),
                                amount_minor=to_minor(Decimal(str(row["Amount"] or 0)), row["Cur"]),
                                cadence=row["Every"], next_due=pd.Timestamp(row["Next"]).date(),
                                category_id=cat_id, status=row["Status"])
                except ValueError as e:
                    errors.append(f"{row['What']}: {e}")
            st.session_state["recurring_editor_v"] = version + 1
            if errors:
                st.session_state["recurring_errors"] = errors
            st.toast(f"Saved {len(full) + len(status_only) - len(errors)} change(s)")
            st.rerun()
    for err in st.session_state.pop("recurring_errors", []):
        st.error(err)

# --- add / remove ---
with st.expander("Add a recurring item", icon=":material/add:"):
    st.caption("For anything regular the detector can't see yet, e.g. a fixed monthly allowance or rent you "
               "receive. It counts as confirmed and feeds the 30-day forecast.")
    categories = [r[0] for r in conn.execute("SELECT name FROM categories ORDER BY kind, name")]
    with st.form("add_recurring", clear_on_submit=True):
        a1, a2 = st.columns(2)
        acct = a1.selectbox("Account", accounts, format_func=lambda a: f"{a.name} ({a.currency})")
        name = a2.text_input("Name", placeholder="e.g. Monthly allowance")
        b1, b2, b3 = st.columns(3)
        direction = b1.radio("Direction", ["Money in", "Money out"], horizontal=True)
        amount = b2.number_input("Amount", min_value=0.0, step=10.0, format="%.2f")
        every = b3.selectbox("Every", ["monthly", "weekly", "quarterly", "yearly"])
        c1, c2 = st.columns(2)
        nxt = c1.date_input("Next date", value=today, format="DD/MM/YYYY")
        category = c2.selectbox("Category (optional)", ["—", *categories])
        if st.form_submit_button("Add recurring item", type="primary"):
            if not name.strip() or amount <= 0:
                st.error("Give it a name and an amount above zero.")
            else:
                account_id = conn.execute("SELECT id FROM accounts WHERE key = ?", (acct.key,)).fetchone()[0]
                cat_id = None if category == "—" else conn.execute(
                    "SELECT id FROM categories WHERE name = ?", (category,)).fetchone()[0]
                minor = to_minor(Decimal(str(amount)), acct.currency) * (1 if direction == "Money in" else -1)
                add_manual(conn, account_id, name.strip(), minor, acct.currency, every, nxt, cat_id)
                st.toast(f"Added {name.strip()}: {money(minor, acct.currency, 2)} {every}")
                st.rerun()

if rows:
    with st.expander("Remove a recurring item", icon=":material/delete:"):
        st.caption("Removes it completely. A detected item can come back if the payments continue; set its status "
                   "to **ignored** instead to keep it out for good.")
        options = {f"{r['merchant'].title()} · {r['account']} · {money(r['expected_amount_minor'], r['currency'], 2)} "
                   f"{r['cadence']}": r["id"] for r in rows}
        pick = st.selectbox("Item", list(options), key="remove_recurring")
        if st.button("Remove", key="remove_recurring_btn"):
            remove(conn, options[pick])
            st.toast(f"Removed {pick.split(' · ')[0]}")
            st.rerun()
