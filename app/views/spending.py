from datetime import date

import pandas as pd
import plotly.graph_objects as go
import streamlit as st
from common import (
    FONT, currency_picker, get_db, money, month_label, month_picker, open_category, palette, rates_or_none, series, show,
    style, table,
)

from fintrack.cashflow.recurring import add_months
from fintrack.cashflow.summary import month_list
from fintrack.reports import category_spend, category_trend, prev_month, shares, top_merchants

conn, settings, _ = get_db()
pal = palette()
st.title("Spending")

c1, c2 = st.columns([3, 2])
with c1:
    currency, combined = currency_picker(conn, settings, key="spend_cur")
with c2:
    month = month_picker(conn, key="spend_month")
rates = rates_or_none(conn) if combined else None
last = prev_month(month)

this_spend = category_spend(conn, month, currency, combined=combined, rates=rates)
last_spend = category_spend(conn, last, currency, combined=combined, rates=rates)

# --- filter + view ---
all_cats = sorted(set(this_spend) | set(last_spend), key=lambda c: -this_spend.get(c, 0))
f1, f2 = st.columns([3, 2])
with f1:
    excluded = set(st.multiselect(
        "Leave out", all_cats, key="spend_exclude", placeholder="e.g. Rent & Housing",
        help="Removed categories are left out of the totals, the percentages and the merchant list.",
    ))
with f2:
    view = st.segmented_control("Show", ["% of spending", "Amount", "Pie chart"], default="% of spending",
                                key="spend_view") or "% of spending"
as_pct = view != "Amount"
PIE_SLICES = 7  # + "Other" = 8, the categorical palette's limit

kept_now = {k: v for k, v in this_spend.items() if k not in excluded}
kept_before = {k: v for k, v in last_spend.items() if k not in excluded}
total_now, total_before = sum(kept_now.values()), sum(kept_before.values())
share_now, share_before = shares(this_spend, excluded), shares(last_spend, excluded)

st.subheader("By category")
click_v = st.session_state.get("spend_click_v", 0)
if not kept_now and not kept_before:
    st.info("No spending in this view for this month." + (" Try leaving out fewer categories." if excluded else ""))
else:
    left_out = sum(this_spend.get(c, 0) for c in excluded)
    st.caption(
        f"{month_label(month)}: {money(total_now, currency)} · {month_label(last)}: {money(total_before, currency)}"
        + (f" · leaving out {money(left_out, currency)} ({', '.join(sorted(excluded))})" if excluded else "")
        + (" · converted at each transaction's ECB rate" if combined else "")
    )
    cats = sorted(set(kept_now) | set(kept_before), key=lambda c: (kept_now.get(c, 0), kept_before.get(c, 0)))

    if view == "Pie chart":
        # Colour follows the category (its rank before any filtering), so leaving one out never repaints the rest
        colours = series(pal)
        slot = {c: colours[i] for i, c in enumerate(all_cats[:PIE_SLICES])}
        ranked = sorted(kept_now, key=lambda c: -kept_now[c])
        big = [c for c in ranked if c in slot and share_now.get(c, 0) >= 0.03][:PIE_SLICES]  # tiny slices -> Other
        rest = [c for c in ranked if c not in big]
        labels = big + (["Other"] if rest else [])
        amounts = [kept_now[c] for c in big] + ([sum(kept_now[c] for c in rest)] if rest else [])
        if not amounts:
            st.info(f"No spending in {month_label(month)} for this view.")
        else:
            fig = go.Figure(go.Pie(
                labels=labels, values=[a / 100 for a in amounts], hole=0.55, sort=False, direction="clockwise",
                marker=dict(colors=[slot[c] for c in big] + ([pal.prev] if rest else []),
                            line=dict(color=pal.surface, width=2)),
                texttemplate="%{label}<br>%{percent:.0%}", textposition="outside", textfont=dict(color=pal.ink2, size=12),
                customdata=[money(a, currency) for a in amounts],
                hovertemplate="%{label}<br>%{percent:.1%} · %{customdata}<extra></extra>",
            ))
            fig.update_layout(
                annotations=[dict(text=f"<b>{money(total_now, currency)}</b><br>{month_label(month)}", x=0.5, y=0.5,
                                  showarrow=False, font=dict(size=15, color=pal.ink))],
                height=460, margin=dict(l=70, r=70, t=60, b=40), showlegend=False,
                paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
                font=dict(family=FONT, color=pal.ink2, size=13),
                hoverlabel=dict(bgcolor=pal.surface, bordercolor=pal.grid, font=dict(family=FONT, color=pal.ink)),
            )
            show(fig)  # Streamlit doesn't report clicks on pie slices; the buttons below open a category
            if rest:
                st.caption("Other = " + ", ".join(f"{c} {share_now[c]:.0%}" for c in rest))
            if total_before:
                st.caption(f"{month_label(last)} for comparison: "
                           + " · ".join(f"{c} {share_before[c]:.0%}" for c in sorted(kept_before, key=lambda c: -kept_before[c])[:5]))

    def values(spend, share):
        return [round(share.get(c, 0) * 100, 1) for c in cats] if as_pct else [spend.get(c, 0) / 100 for c in cats]

    def hover(spend, share):
        return [f"{share.get(c, 0):.0%} · {money(spend.get(c, 0), currency)}" for c in cats]

    if view != "Pie chart":
        fig = go.Figure()
        fig.add_bar(y=cats, x=values(kept_before, share_before), name=month_label(last), orientation="h",
                    marker_color=pal.prev, customdata=hover(kept_before, share_before),
                    hovertemplate=f"%{{y}}<br>{month_label(last)}: %{{customdata}}<extra></extra>")
        fig.add_bar(y=cats, x=values(kept_now, share_now), name=month_label(month), orientation="h",
                    marker_color=pal.s1, customdata=hover(kept_now, share_now),
                    text=[(f"{share_now[c]:.0%} · {money(kept_now[c], currency)}" if as_pct else money(kept_now[c], currency))
                          if kept_now.get(c) else "" for c in cats],
                    textposition="outside", textfont=dict(color=pal.ink2, size=12), cliponaxis=False,
                    hovertemplate=f"%{{y}}<br>{month_label(month)}: %{{customdata}}<extra></extra>")
        fig.update_layout(barmode="group", bargap=0.3, bargroupgap=0.12)
        style(fig, pal, height=max(240, 46 * len(cats) + 70), currency=None if as_pct else currency, value_axis="x")
        longest = max([*values(kept_now, share_now), *values(kept_before, share_before)] or [1])
        fig.update_xaxes(range=[0, longest * (1.45 if as_pct else 1.25)], ticksuffix="%" if as_pct else "",
                         tickformat=".0f" if as_pct else "~s")
        clicked = show(fig, key=f"spend_bars_{click_v}")
        for pt in clicked.selection.points if clicked else []:
            open_category(pt["y"], last if pt.get("curve_number") == 0 else month, currency)

    picked = st.pills("See the transactions in", sorted(kept_now, key=lambda c: -kept_now[c]),
                      key=f"spend_pick_{click_v}", help="On the bar views you can also click a bar")
    if picked:
        open_category(picked, month, currency)
    table(pd.DataFrame({
        "Category": cats[::-1],
        f"{month_label(month)} %": [f"{share_now.get(c, 0):.1%}" for c in cats[::-1]],
        month_label(month): [money(kept_now.get(c, 0), currency, 2) for c in cats[::-1]],
        f"{month_label(last)} %": [f"{share_before.get(c, 0):.1%}" for c in cats[::-1]],
        month_label(last): [money(kept_before.get(c, 0), currency, 2) for c in cats[::-1]],
    }))

st.subheader("Trends")
anchor = date.fromisoformat(f"{month}-01")
# Every category ever spent on, biggest first: a stable list for the picker and for colours
_, all_time = category_trend(conn, month_list(date.today(), 120), currency, combined=combined, rates=rates)
ranked_all = list(all_time)
span = st.segmented_control("Period", ["3 months", "6 months", "12 months"], default="6 months",
                            key="trend_span") or "6 months"
picked_cats = st.multiselect(
    "Categories", ranked_all, default=[c for c in ranked_all if c not in excluded][:4], max_selections=8,
    key="trend_cats", placeholder="Pick up to 8", help="Up to 8 at a time so every line keeps its own colour.")
trend_months, trend = category_trend(conn, month_list(anchor, int(span.split()[0])), currency,
                                     combined=combined, rates=rates)
shown_cats = [c for c in picked_cats if c not in excluded]
if len(trend_months) < 2:
    st.info("Trends need at least two months of history.")
elif not shown_cats:
    st.info("Pick one or more categories to see how they change month to month.")
else:
    # Colour follows the category: the 8 biggest-ever categories own a slot; others take a free one
    colours = series(pal)
    slot = {c: colours[i] for i, c in enumerate(ranked_all[:8])}
    free = [col for col in colours if col not in {slot[c] for c in shown_cats if c in slot}]
    for c in shown_cats:
        if c not in slot:
            slot[c] = free.pop(0)
    x = [date.fromisoformat(f"{m}-01") for m in trend_months]
    label_ends = len(shown_cats) <= 4
    fig = go.Figure()
    for c in shown_cats:
        vals = trend.get(c, [0] * len(trend_months))
        fig.add_scatter(
            x=x, y=[v / 100 for v in vals], name=c, mode="lines+markers+text" if label_ends else "lines+markers",
            line=dict(color=slot[c], width=2), marker=dict(size=8, color=slot[c], line=dict(color=pal.surface, width=2)),
            text=[""] * (len(vals) - 1) + [c] if label_ends else None, textposition="middle right",
            textfont=dict(color=pal.ink2, size=12), cliponaxis=False,
            customdata=[money(v, currency) for v in vals], hovertemplate=f"{c}: %{{customdata}}<extra></extra>",
        )
    style(fig, pal, height=340, currency=currency, value_axis="y")
    fig.update_layout(hovermode="x unified", margin=dict(l=4, r=150 if label_ends else 12, t=36, b=4))
    fig.update_xaxes(tickformat="%b %Y", dtick="M1", range=[x[0] - pd.Timedelta(days=10), x[-1] + pd.Timedelta(days=10)])
    fig.update_yaxes(rangemode="tozero")
    show(fig)
    first_m, last_m = trend_months[0], trend_months[-1]
    moves = []
    for c in shown_cats:
        vals = trend.get(c, [0] * len(trend_months))
        moves.append(f"{c} {money(vals[0], currency)} → {money(vals[-1], currency)}")
    st.caption(f"{month_label(first_m)} → {month_label(last_m)}: " + " · ".join(moves)
               + (" · leaving out " + ", ".join(sorted(excluded)) if excluded & set(picked_cats) else ""))
    table(pd.DataFrame({"Month": [month_label(m) for m in trend_months],
                        **{c: [money(v, currency, 2) for v in trend.get(c, [0] * len(trend_months))] for c in shown_cats}}))

st.subheader("Top merchants")
period = st.segmented_control("Period", ["This month", "Last 3 months"], default="This month", key="merch_period") or "This month"
start = date.fromisoformat(f"{month}-01")
end = date.fromordinal(add_months(start, 1).toordinal() - 1)
if period == "Last 3 months":
    start = add_months(start, -2)
top = top_merchants(conn, start, end, currency, combined=combined, rates=rates, limit=10, exclude_categories=excluded)
if not top:
    st.info("No spending in this period.")
else:
    period_total = sum(m.spend for m in top_merchants(conn, start, end, currency, combined=combined, rates=rates,
                                                     limit=10_000, exclude_categories=excluded))
    top = top[::-1]
    pct = [m.spend / period_total if period_total else 0 for m in top]
    fig = go.Figure(go.Bar(
        y=[m.merchant for m in top], x=[p * 100 if as_pct else m.spend / 100 for p, m in zip(pct, top)],
        orientation="h", marker_color=pal.s1,
        text=[f"{p:.0%} · {money(m.spend, currency)}" if as_pct else money(m.spend, currency) for p, m in zip(pct, top)],
        textposition="outside", cliponaxis=False, textfont=dict(color=pal.ink2, size=12),
        customdata=[[money(m.spend, currency, 2), m.count, f"{p:.1%}"] for p, m in zip(pct, top)],
        hovertemplate="%{y}<br>%{customdata[0]} · %{customdata[2]} of spending · %{customdata[1]} payment(s)<extra></extra>",
    ))
    fig.update_layout(bargap=0.4)
    style(fig, pal, height=max(220, 34 * len(top) + 40), currency=None if as_pct else currency, value_axis="x",
          legend=False)
    longest = max(p * 100 if as_pct else m.spend / 100 for p, m in zip(pct, top))
    fig.update_xaxes(range=[0, longest * (1.45 if as_pct else 1.25)], ticksuffix="%" if as_pct else "",
                     tickformat=".0f" if as_pct else "~s")
    show(fig)
    st.caption(f"Share of all spending in this period ({money(period_total, currency)}), after leaving out the "
               "categories above.")
    table(pd.DataFrame({"Merchant": [m.merchant for m in top[::-1]],
                        "Spent": [money(m.spend, currency, 2) for m in top[::-1]],
                        "Share": [f"{p:.1%}" for p in pct[::-1]],
                        "Payments": [m.count for m in top[::-1]]}))
