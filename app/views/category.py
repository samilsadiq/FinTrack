"""One category's transactions for one month: the list behind a bar or slice on the Spending page.
Opened by clicking the chart, or directly with ?cat=Travel&month=2026-11."""

from datetime import date

import streamlit as st
from common import currency_picker, get_db, money, month_label, page_css, rates_or_none
from txn_editor import editor_options, transaction_editor

from fintrack.reports import category_spend, category_transactions, transactions
from fintrack.cashflow.recurring import add_months
from fintrack.categorize.engine import set_category

conn, settings, _ = get_db()
page_css()
qp = st.query_params

if st.button("Back to Spending", icon=":material/arrow_back:"):
    st.switch_page("views/spending.py")

categories = [r[0] for r in conn.execute("SELECT name FROM categories ORDER BY name")]
expense_cats = [r[0] for r in conn.execute("SELECT name FROM categories WHERE kind = 'expense' ORDER BY name")]
months = [r[0] for r in conn.execute("SELECT DISTINCT substr(posted_date, 1, 7) FROM transactions ORDER BY 1 DESC")]
months = months or [date.today().strftime("%Y-%m")]

# Query params pick the starting view; the pickers below can change it
if qp.get("month") in months:
    st.session_state.setdefault("cat_month", qp["month"])
if qp.get("cat") in [*expense_cats, "Uncategorized"]:
    st.session_state.setdefault("cat_name", qp["cat"])

c1, c2, c3 = st.columns([2, 2, 2])
with c1:
    category = st.selectbox("Category", [*expense_cats, "Uncategorized"], key="cat_name")
with c2:
    month = st.selectbox("Month", months, format_func=month_label, key="cat_month")
with c3:
    currency, combined = currency_picker(conn, settings, key="cat_cur")
st.query_params.update({"cat": category, "month": month})
rates = rates_or_none(conn) if combined else None

lines = category_transactions(conn, month, category, currency, combined=combined, rates=rates)
total = -sum(line.counted_minor for line in lines)
in_chart = category_spend(conn, month, currency, combined=combined, rates=rates).get(category, 0)

st.title(f"{category} · {month_label(month)}")
st.markdown(f"<div class='hero'>{money(total, currency, 2)}</div>", unsafe_allow_html=True)
split = [line for line in lines if line.share_minor is not None]
back = [line for line in lines if line.counted_minor > 0]
notes = [f"{len(lines)} transaction(s)"]
if split:
    notes.append(f"{len(split)} split, counting your share only "
                 f"({money(sum(abs(line.amount_minor) - abs(line.share_minor) for line in split), currency, 2)} owed by others)")
if back:
    notes.append(f"{money(sum(line.counted_minor for line in back), currency, 2)} of refunds netted off")
st.caption(" · ".join(notes))
if total != in_chart and total > 0:
    st.caption(f"The Spending chart shows {money(in_chart, currency, 2)}.")
elif total <= 0 and lines:
    st.caption("Refunds outweigh spending here, so this category doesn't appear in the Spending chart this month.")

st.subheader("Transactions")
st.caption("Change **Category** to move one out · set **My share** or **Split ÷** for a bill you shared · "
           "Save to update the total.")
remember, cadence = editor_options("cat")
transaction_editor(
    conn,
    [dict(id=line.id, posted_date=line.posted_date, account_name=line.account_name, merchant=line.merchant,
          amount_minor=line.amount_minor, currency=line.currency, category=line.category,
          share_minor=line.share_minor, recurring_id=line.recurring_id, description_raw=line.description_raw)
     for line in lines],
    categories, key=f"cat_editor_{category}_{month}", remember=remember, cadence=cadence,
    height=min(520, 38 * (len(lines) + 1) + 4),
)

st.subheader(f"Add to {category}")
first = date.fromisoformat(f"{month}-01")
last = date.fromordinal(add_months(first, 1).toordinal() - 1)
search = st.text_input("Find transactions from this month", placeholder="Merchant or description", key="cat_add_search")
others = [r for r in transactions(conn, start=first, end=last, search=search or None)
          if (r["category"] or "Uncategorized") != category]
if not others:
    st.caption("No other transactions this month" + (" match that search." if search else "."))
else:
    label = {r["id"]: f"{r['posted_date']} · {r['merchant'] or r['description_raw'][:40]} · "
                      f"{money(r['amount_minor'], r['currency'], 2)} · now {r['category'] or 'Uncategorized'}"
             for r in others}
    picked = st.multiselect("Transactions to move here", list(label), format_func=label.get, key="cat_add_pick",
                            placeholder="Pick one or more")
    remember_add = st.toggle("Remember for the merchant", value=False, key="cat_add_remember",
                             help="On: future transactions from the same merchant also go to this category.")
    if picked and st.button(f"Move {len(picked)} to {category}", type="primary"):
        if category == "Uncategorized":
            st.error("Pick a category to move them to.")
        else:
            for txn_id in picked:
                set_category(conn, txn_id, category, remember=remember_add)
            st.session_state.pop("cat_add_pick", None)
            st.toast(f"Moved {len(picked)} to {category}")
            st.rerun()
