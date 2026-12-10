from datetime import date, timedelta

import pandas as pd
import streamlit as st
from common import get_db, money
from txn_editor import editor_options, transaction_editor

from fintrack import pending
from fintrack.db import SETTLED_CATEGORY
from fintrack.reports import transactions

conn, settings, accounts = get_db()
st.title("Transactions")

categories = [r[0] for r in conn.execute("SELECT name FROM categories ORDER BY name")]
c1, c2 = st.columns([2, 1])
search = c1.text_input("Search", placeholder="Merchant or description")
date_range = c2.date_input("Dates", value=(date.today() - timedelta(days=90), date.today()), format="DD/MM/YYYY")
c3, c4 = st.columns([2, 1])
account_names = {a.name: a.key for a in accounts}
chosen = c3.multiselect("Accounts", list(account_names), placeholder="All accounts")
category_filter = c4.selectbox("Category", ["All", "Uncategorized", "Transfers", *categories])

start, end = (date_range + (None,))[:2] if isinstance(date_range, tuple) else (date_range, None)
rows = transactions(
    conn, start=start, end=end or start, account_keys=[account_names[n] for n in chosen] or None,
    category=None if category_filter == "All" else category_filter, search=search or None,
)

# Pending payments: the bank already counts them in your balance but hasn't booked them yet
names = {a.key: a.name for a in accounts}
wanted = {account_names[n] for n in chosen} or set(names)
waiting = [dict(p, account=names.get(k, k)) for k, items in pending.load(settings).items() if k in wanted for p in items]
if search:
    waiting = [p for p in waiting if search.lower() in (p["description"] + " " + p["merchant"]).lower()]
if waiting and category_filter == "All":
    st.markdown(f"**Pending ({len(waiting)})**: already in your bank balance, not booked yet")
    st.dataframe(pd.DataFrame({
        "Date": [p["date"] for p in waiting], "Account": [p["account"] for p in waiting],
        "Merchant": [p["merchant"] for p in waiting], "Amount": [p["amount_minor"] / 100 for p in waiting],
        "Cur": [p["currency"] for p in waiting], "Description": [p["description"] for p in waiting],
    }), hide_index=True, width="stretch", column_config={"Amount": st.column_config.NumberColumn(format="%.2f")})
    st.caption("Not counted in spending, income or the totals below until the bank books it; it then moves into "
               "the table below on the next sync, where you can categorize it.")

totals = {}
for r in rows:
    totals[r["currency"]] = totals.get(r["currency"], 0) + r["amount_minor"]
st.caption(f"{len(rows)} transaction(s) · net " + " · ".join(money(v, c, 2) for c, v in sorted(totals.items())))

remember, cadence = editor_options("tx")
st.caption(f"Tips: split a shared bill by typing **My share** (or the number of people in **Split ÷**); only your "
           f"share counts as spending, and tag friends' repayments **{SETTLED_CATEGORY}**. Use {SETTLED_CATEGORY} on "
           "the payment itself only when none of it was yours. Tick **Make recurring** to project a payment forward.")
transaction_editor(conn, [dict(r) for r in rows], categories, key="tx_editor", remember=remember, cadence=cadence)
