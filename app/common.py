"""Shared helpers for the dashboard pages: database, theme palette, formatting, pickers, chart styling."""

from __future__ import annotations

from datetime import date, datetime
from types import SimpleNamespace

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

from fintrack.cashflow.fx import RateTable
from fintrack.config import load_accounts, load_settings
from fintrack.db import connect, init_db, upsert_accounts

SYMBOL = {"INR": "₹", "EUR": "€", "USD": "$", "GBP": "£"}
FONT = 'system-ui, -apple-system, "Segoe UI", sans-serif'

# Validated palette (dataviz reference instance): categorical slots 1-2, chrome, status.
LIGHT = SimpleNamespace(surface="#fcfcfb", ink="#0b0b0b", ink2="#52514e", muted="#898781", grid="#e1e0d9",
                        axis="#c3c2b7", s1="#2a78d6", s2="#eb6834", prev="#c3c2b7", critical="#d03b3b")
DARK = SimpleNamespace(surface="#1a1a19", ink="#f0efec", ink2="#c3c2b7", muted="#898781", grid="#2c2c2a",
                       axis="#383835", s1="#3987e5", s2="#d95926", prev="#52514e", critical="#d03b3b")


# Validated 8-slot categorical palette (fixed order; adjacent pairs pass the CVD/contrast checks)
SERIES_LIGHT = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
SERIES_DARK = ["#3987e5", "#d95926", "#199e70", "#c98500", "#d55181", "#0ca30c", "#9085e9", "#e66767"]


def series(pal: SimpleNamespace) -> list[str]:
    return SERIES_DARK if pal is DARK else SERIES_LIGHT


def page_css() -> None:
    st.markdown(
        """<style>
        .hero-label { font-size: 0.9rem; opacity: 0.75; margin-bottom: -0.25rem; }
        .hero { font-size: 3.25rem; font-weight: 600; line-height: 1.15; margin-bottom: 0.25rem; }
        .hero-sub { font-size: 0.85rem; opacity: 0.7; }
        @media (max-width: 640px) { .hero { font-size: 2.75rem; } }
        </style>""",
        unsafe_allow_html=True,
    )


def get_db():
    settings = load_settings()
    if not settings.accounts_path.exists():
        st.error(f"No accounts configured. Run `uv run fintrack init` first (looked in {settings.data_dir}).")
        st.stop()
    accounts = load_accounts(settings.accounts_path)
    conn = connect(settings.db_path)
    init_db(conn)
    upsert_accounts(conn, accounts)
    return conn, settings, accounts


STATUS_ICON = {"ok": "✅", "skipped": "⏭️", "error": "⚠️"}


def refresh_sidebar() -> None:
    """Sidebar 'Refresh now' button: runs the same sync as the nightly job, then reloads the page."""
    from fintrack.reports import sync_status
    from fintrack.sync import SyncAlreadyRunning, run_sync, setup_logging, sync_lock

    with st.sidebar:
        st.divider()
        if st.button("Refresh now", icon=":material/sync:", width="stretch",
                     help="Fetch new transactions from Revolut, Société Générale and Splitwise right away"):
            conn, settings, accounts = get_db()
            setup_logging(settings)
            try:
                with st.spinner("Syncing… (about 10–30 seconds)"), sync_lock(settings):
                    results = run_sync(conn, settings, accounts)
            except SyncAlreadyRunning:
                st.session_state["refresh_result"] = ("info", "A sync is already running; try again in a minute.")
            except Exception as e:  # noqa: BLE001
                st.session_state["refresh_result"] = ("error", f"Sync failed: {type(e).__name__}: {e}")
            else:
                errors = [s for s, r in results.items() if r == "error"]
                summary = " · ".join(f"{STATUS_ICON.get(r, '')} {s.replace('_', ' ')}" for s, r in results.items())
                st.session_state["refresh_result"] = ("warning" if errors else "success", summary)
            st.rerun()

        kind, text = st.session_state.pop("refresh_result", (None, None))
        if kind:
            getattr(st, kind)(text)
            if kind == "warning":
                st.caption("Details: data/logs/sync.log")
        conn, _, _ = get_db()
        last = sync_status(conn).last_success
        st.caption(f"Last sync: {last:%d %b, %H:%M} ({ago(last)})" if last else "Last sync: never")


def palette() -> SimpleNamespace:
    try:
        return DARK if st.context.theme.type == "dark" else LIGHT
    except Exception:  # noqa: BLE001 — older Streamlit / no theme info
        return LIGHT


def money(minor: int | float, currency: str, decimals: int = 0) -> str:
    value = minor / 100
    sign = "-" if value < 0 else ""
    return f"{sign}{SYMBOL.get(currency, currency + ' ')}{abs(value):,.{decimals}f}"


def signed_money(minor: int, currency: str) -> str:
    return ("+" if minor > 0 else "") + money(minor, currency)


def ago(ts: datetime) -> str:
    secs = (datetime.now() - ts).total_seconds()
    if secs < 3600:
        return f"{int(secs // 60)} min ago"
    if secs < 86400:
        return f"{int(secs // 3600)} h ago"
    return f"{int(secs // 86400)} days ago"


def rates_or_none(conn) -> RateTable | None:
    rates = RateTable(conn)
    currencies = {r[0] for r in conn.execute("SELECT DISTINCT currency FROM accounts")}
    return rates if all(rates.has(c) for c in currencies) else None


def currency_picker(conn, settings, key: str, allow_combined: bool = True) -> tuple[str, bool]:
    """Returns (currency, combined)."""
    currencies = [r[0] for r in conn.execute("SELECT DISTINCT currency FROM accounts ORDER BY currency")]
    options = list(currencies)
    combined_label = f"All in {settings.reporting_currency}"
    if allow_combined and rates_or_none(conn) is not None and len(currencies) > 1:
        options.append(combined_label)
    choice = st.segmented_control("Currency", options, default=options[0], key=key) or options[0]
    if choice == combined_label:
        return settings.reporting_currency, True
    return choice, False


def data_months(conn) -> list[str]:
    return [r[0] for r in conn.execute(
        "SELECT DISTINCT substr(posted_date, 1, 7) FROM transactions ORDER BY 1 DESC")]


def month_label(month: str) -> str:
    return datetime.strptime(month, "%Y-%m").strftime("%b %Y")


def month_picker(conn, key: str) -> str:
    months = data_months(conn) or [date.today().strftime("%Y-%m")]
    return st.selectbox("Month", months, format_func=month_label, key=key)


def style(fig: go.Figure, pal: SimpleNamespace, *, height: int, currency: str | None = None,
          value_axis: str = "y", legend: bool = True) -> go.Figure:
    axis = dict(gridcolor=pal.grid, gridwidth=1, linecolor=pal.axis, zerolinecolor=pal.axis, zerolinewidth=1,
                tickfont=dict(color=pal.muted, size=12), title=None, automargin=True)
    value = dict(axis, tickprefix=SYMBOL.get(currency, "") if currency else "", tickformat="~s", separatethousands=True)
    category = dict(axis, showgrid=False)
    fig.update_layout(
        height=height,
        margin=dict(l=4, r=12, t=36 if legend else 8, b=4),
        paper_bgcolor="rgba(0,0,0,0)",
        plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family=FONT, color=pal.ink2, size=13),
        hoverlabel=dict(bgcolor=pal.surface, bordercolor=pal.grid, font=dict(family=FONT, color=pal.ink, size=13)),
        showlegend=legend,
        legend=dict(orientation="h", x=0, y=1.02, yanchor="bottom", font=dict(color=pal.ink2), bgcolor="rgba(0,0,0,0)"),
        barcornerradius=4,
        dragmode=False,
    )
    if value_axis == "y":
        fig.update_yaxes(**value)
        fig.update_xaxes(**category)
    else:
        fig.update_xaxes(**value)
        fig.update_yaxes(**category)
    return fig


def show(fig: go.Figure, key: str | None = None):
    """With a key, clicks on the chart rerun the page and the click is returned (event.selection.points)."""
    config = {"displayModeBar": False, "responsive": True}
    if key is None:
        return st.plotly_chart(fig, theme=None, config=config, width="stretch")
    fig.update_layout(dragmode="select", clickmode="event+select")  # clicks select a bar/slice
    return st.plotly_chart(fig, theme=None, config=config, width="stretch", key=key, on_select="rerun",
                           selection_mode="points")


def open_category(category: str, month: str, currency: str) -> None:
    """Go to the Category page for one category and month."""
    st.session_state["cat_name"], st.session_state["cat_month"] = category, month
    st.session_state["spend_click_v"] = st.session_state.get("spend_click_v", 0) + 1  # forget the click
    st.switch_page("views/category.py", query_params={"cat": category, "month": month})


def table(df: pd.DataFrame, label: str = "Show as table") -> None:
    with st.expander(label):
        st.dataframe(df, hide_index=True, width="stretch")
