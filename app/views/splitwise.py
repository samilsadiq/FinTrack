from datetime import date

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from common import ago, get_db, money, page_css, palette, series, show, style

from fintrack import splitwise
from fintrack.cashflow.summary import month_list

conn, settings, accounts = get_db()
page_css()
st.title("Splitwise")

if not settings.splitwise_api_key:
    st.info("Splitwise isn't connected. Get a personal API key at **secure.splitwise.com/apps** (Register your "
            "application → Create API key), type it into `.env` as `SPLITWISE_API_KEY=...`, then press "
            "**Refresh now**.", icon=":material/link_off:")
    st.stop()

last = splitwise.last_sync(conn)
st.caption(f"Last Splitwise sync: {last:%d %b %Y, %H:%M} ({ago(last)})" if last
           else "Not synced yet. Press **Refresh now** in the sidebar.")

# --- balances with friends ---
rows = splitwise.balances(conn)
by_cur: dict[str, int] = {}
for b in rows:
    by_cur[b["currency"]] = by_cur.get(b["currency"], 0) + b["amount_minor"]
if not rows:
    st.success("You're all settled up with everyone.", icon=":material/check_circle:")
else:
    for cur, net in sorted(by_cur.items()):
        label = "Friends owe you, in total" if net >= 0 else "You owe, in total"
        st.markdown(f"<div class='hero-label'>{label} · {cur}</div><div class='hero'>{money(abs(net), cur, 2)}</div>",
                    unsafe_allow_html=True)
    owed = [b for b in rows if b["amount_minor"] > 0]
    owing = [b for b in rows if b["amount_minor"] < 0]
    c1, c2 = st.columns(2)
    with c1:
        st.subheader("Owe you")
        for b in owed:
            st.metric(b["friend_name"], money(b["amount_minor"], b["currency"], 2), border=True)
        if not owed:
            st.caption("Nobody.")
    with c2:
        st.subheader("You owe")
        for b in owing:
            st.metric(b["friend_name"], money(-b["amount_minor"], b["currency"], 2), border=True)
        if not owing:
            st.caption("Nobody.")

# --- your share of bills friends paid (not in your bank) ---
st.subheader("Your share of bills friends paid")
st.caption("These never show up in your bank, so they aren't in Spending. They're your real spending all the same; "
           "your settle-up transfers are tagged *Settled with friends* so they don't count twice.")
today = date.today()
months = month_list(today, 6)
start = date.fromisoformat(months[0] + "-01")
shares = splitwise.friend_paid_shares(conn, start, today)
if not shares:
    st.caption("None in the last 6 months.")
else:
    df = pd.DataFrame([dict(r) for r in shares])
    df["month"] = df["date"].str[:7]
    pal = palette()
    fig = go.Figure()
    for i, cur in enumerate(sorted(df["currency"].unique())):
        sub = df[df["currency"] == cur].groupby("month")["my_owed_minor"].sum().reindex(months, fill_value=0)
        fig.add_bar(x=[pd.Timestamp(m + "-01").strftime("%b") for m in months], y=sub.values / 100, name=cur,
                    marker_color=series(pal)[i % 8], hovertemplate="%{x}: %{y:,.2f} " + cur + "<extra></extra>")
    show(style(fig, pal, height=260, currency=df["currency"].iloc[0], legend=df["currency"].nunique() > 1))
    this_month = df[df["month"] == months[-1]]
    if not this_month.empty:
        parts = [money(v, c, 2) for c, v in this_month.groupby("currency")["my_owed_minor"].sum().items()]
        st.caption(f"This month so far: {' · '.join(parts)}")

# --- recent shared expenses ---
st.subheader("Recent shared expenses")
recent = splitwise.recent_expenses(conn, days=90)
if not recent:
    st.caption("No shared expenses in the last 90 days.")
else:
    def who_paid(r) -> str:
        if r["is_payment"]:
            return "Settle-up"
        return "You" if r["my_paid_minor"] > 0 else "A friend"

    st.dataframe(pd.DataFrame({
        "Date": [r["date"] for r in recent],
        "Description": [r["description"] for r in recent],
        "Group": [r["group_name"] or "" for r in recent],
        "Category": [r["category"] or "" for r in recent],
        "Total": [r["cost_minor"] / 100 for r in recent],
        "Your share": [None if r["is_payment"] else r["my_owed_minor"] / 100 for r in recent],
        "Cur": [r["currency"] for r in recent],
        "Paid by": [who_paid(r) for r in recent],
        "Matched in bank": ["✓" if r["matched_txn_id"] else "" for r in recent],
    }), hide_index=True, width="stretch", column_config={
        "Total": st.column_config.NumberColumn(format="%.2f"),
        "Your share": st.column_config.NumberColumn(format="%.2f"),
    })
    st.caption("When you paid a shared bill by card, the matching bank payment gets **My share** set automatically "
               "(same amount within 3 days). Anything you edited yourself is never changed.")
