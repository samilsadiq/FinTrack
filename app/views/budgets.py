import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from common import currency_picker, get_db, money, month_label, month_picker, palette, show, style

from fintrack.ingest.amounts import to_minor
from fintrack.reports import budget_vs_actual, budgets_for, category_spend, set_budget

conn, settings, _ = get_db()
pal = palette()
st.title("Budgets")

c1, c2 = st.columns([3, 2])
with c1:
    currency, _ = currency_picker(conn, settings, key="budget_cur", allow_combined=False)
with c2:
    month = month_picker(conn, key="budget_month")

lines = budget_vs_actual(conn, month, currency)
if lines:
    total_budget = sum(b.budget for b in lines)
    total_spent = sum(b.actual for b in lines)
    m1, m2, m3 = st.columns(3)
    m1.metric("Budgeted", money(total_budget, currency), border=True)
    m2.metric("Spent in budgeted categories", money(total_spent, currency), border=True)
    m3.metric("Remaining", money(total_budget - total_spent, currency), border=True)

    ordered = lines[::-1]  # most-used budget at the top
    over_any = any(b.over for b in lines)
    fig = go.Figure()
    fig.add_bar(
        y=[b.category for b in ordered], x=[b.actual / 100 for b in ordered], orientation="h", name="Spent",
        marker_color=[pal.critical if b.over else pal.s1 for b in ordered],
        customdata=[[money(b.actual, currency, 2), money(b.budget, currency, 2)] for b in ordered],
        hovertemplate="%{y}<br>Spent %{customdata[0]} of %{customdata[1]}<extra></extra>",
    )
    fig.add_scatter(
        y=[b.category for b in ordered], x=[b.budget / 100 for b in ordered], mode="markers", name="Budget",
        marker=dict(symbol="line-ns", size=22, line=dict(color=pal.ink, width=2)),
        customdata=[money(b.budget, currency, 2) for b in ordered], hovertemplate="Budget %{customdata}<extra></extra>",
    )
    # Status label sits past whichever is further right (bar end or budget tick), so they never overlap
    widest = max(max(b.actual, b.budget) for b in ordered) / 100
    fig.add_scatter(
        y=[b.category for b in ordered], x=[max(b.actual, b.budget) / 100 + widest * 0.015 for b in ordered],
        mode="text", showlegend=False, hoverinfo="skip", cliponaxis=False,
        text=[(f"⚠ over by {money(-b.remaining, currency)}" if b.over else f"{b.share:.0%} used") for b in ordered],
        textposition="middle right", textfont=dict(color=pal.ink2, size=12),
    )
    fig.update_layout(bargap=0.45)
    style(fig, pal, height=max(220, 44 * len(lines) + 70), currency=currency, value_axis="x")
    fig.update_xaxes(range=[0, widest * 1.22])
    show(fig)
    if over_any:
        st.caption("⚠ Red bars are over budget.")
else:
    st.info(f"No {currency} budgets for {month_label(month)} yet. Set some below.")

st.subheader("Set budgets")
st.caption(f"Monthly amounts in {currency}. A change applies from {month_label(month)} onward. Set 0 to remove.")
expense_cats = [r[0] for r in conn.execute("SELECT name FROM categories WHERE kind = 'expense' ORDER BY name")]
current = budgets_for(conn, month, currency)
spent = category_spend(conn, month, currency)
df = pd.DataFrame({
    "Category": expense_cats,
    "Monthly budget": [current.get(c, 0) / 100 for c in expense_cats],
    f"Spent in {month_label(month)}": [money(spent.get(c, 0), currency, 2) for c in expense_cats],
})
version = st.session_state.setdefault("budget_editor_v", 0)
edited = st.data_editor(
    df, hide_index=True, width="stretch", key=f"budget_editor_{version}",
    column_config={"Monthly budget": st.column_config.NumberColumn(min_value=0, step=100, format="%.0f")},
    disabled=["Category", f"Spent in {month_label(month)}"],
)
if st.button("Save budgets", type="primary"):
    changes = 0
    for (_, before), (_, after) in zip(df.iterrows(), edited.iterrows()):
        if float(after["Monthly budget"] or 0) != float(before["Monthly budget"]):
            set_budget(conn, after["Category"], month, to_minor(float(after["Monthly budget"] or 0), currency), currency)
            changes += 1
    st.session_state["budget_editor_v"] = version + 1
    st.toast(f"Saved {changes} budget change(s)" if changes else "No changes to save")
    st.rerun()
