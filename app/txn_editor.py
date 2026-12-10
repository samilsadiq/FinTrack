"""The editable transaction table used on the Transactions and Category pages: change a category,
set your share of a split payment, make a payment recurring."""

from __future__ import annotations

import math

import pandas as pd
import streamlit as st

from fintrack.cashflow.recurring import recurring_from_transaction
from fintrack.categorize.engine import set_category
from fintrack.db import SETTLED_CATEGORY
from fintrack.splits import set_share, split_evenly

SOURCE_LABEL = {"user": "you", "rule": "rule", "llm": "AI", "none": "—"}


def _blank(v) -> bool:
    return v is None or v is pd.NA or (isinstance(v, float) and math.isnan(v))


def pending_changes(df: pd.DataFrame, edited: pd.DataFrame):
    """Compare the table before and after editing. Returns (category changes, [(txn id, share or None)],
    rows to make recurring). A 'Split ÷' entry wins over a typed share on the same row."""
    cat_changes = edited[(edited["Category"] != df["Category"]) & edited["Category"].notna()]
    share_changes: list[tuple[int, int | None]] = []
    for i in range(len(df)):
        old, new, people = df["My share"].iat[i], edited["My share"].iat[i], edited["Split ÷"].iat[i]
        amount = round(df["Amount"].iat[i] * 100)
        if not _blank(people) and not pd.isna(people) and int(people) >= 1:
            share_changes.append((int(df["id"].iat[i]), split_evenly(amount, int(people))))
        elif _blank(old) != _blank(new) or (not _blank(new) and round(old * 100) != round(new * 100)):
            share_changes.append((int(df["id"].iat[i]), None if _blank(new) else round(new * 100)))
    return cat_changes, share_changes, edited[edited["Make recurring"]]


def editor_options(key: str) -> tuple[bool, str]:
    """The 'remember' toggle and recurring cadence shown above an editor. Returns (remember, cadence)."""
    t1, t2 = st.columns([3, 2])
    remember = t1.toggle("Remember corrections for the merchant", value=True, key=f"{key}_remember",
                         help="On: every other transaction from that merchant, and future ones, get the same category.")
    cadence = t2.selectbox("'Make recurring' repeats", ["monthly", "weekly", "quarterly", "yearly"],
                           key=f"{key}_cadence")
    return remember, cadence


def transaction_editor(conn, rows: list[dict], categories: list[str], *, key: str, remember: bool, cadence: str,
                       height: int = 520, show_account: bool = True) -> None:
    """rows: dicts with id, posted_date, account_name, merchant, amount_minor, currency, category,
    share_minor, recurring_id, description_raw (optional: category_source, is_transfer, needs_review)."""
    if not rows:
        st.info("No transactions to show here.")
        return
    df = pd.DataFrame({
        "id": [r["id"] for r in rows],
        "Date": [r["posted_date"] for r in rows],
        "Account": [r["account_name"] for r in rows],
        "Merchant": [r["merchant"] or "" for r in rows],
        "Amount": [r["amount_minor"] / 100 for r in rows],
        "My share": [abs(r["share_minor"]) / 100 if r.get("share_minor") is not None else None for r in rows],
        "Split ÷": [None for _ in rows],
        "Cur": [r["currency"] for r in rows],
        "Category": [r["category"] for r in rows],
        "Set by": [SOURCE_LABEL.get(r.get("category_source"), r.get("category_source") or "") for r in rows],
        "Flags": [" ".join(x for x in [
            "⚠ review" if r.get("needs_review") else "",
            "🤝 settled" if r["category"] == SETTLED_CATEGORY else ("↔ transfer" if r.get("is_transfer") else ""),
            "↻ recurring" if r.get("recurring_id") else "",
            "✂ split" if r.get("share_minor") is not None else "",
        ] if x) for r in rows],
        "Make recurring": [False for _ in rows],
        "Description": [r["description_raw"] for r in rows],
    })
    df["My share"] = df["My share"].astype("float64")
    df["Make recurring"] = df["Make recurring"].astype(bool)
    df["Split ÷"] = df["Split ÷"].astype("Int64")

    version = st.session_state.setdefault(f"{key}_v", 0)
    edited = st.data_editor(
        df, hide_index=True, width="stretch", height=height, key=f"{key}_{version}",
        column_config={
            "id": None,
            "Account": "Account" if show_account else None,
            "Set by": "Set by" if "category_source" in (rows[0] if rows else {}) else None,
            "Amount": st.column_config.NumberColumn(format="%.2f"),
            "My share": st.column_config.NumberColumn(
                format="%.2f", min_value=0, help="Your part if you split it with others, e.g. 200 of an 800 Airbnb. "
                "Only this counts as spending; clear it to count the full amount."),
            "Split ÷": st.column_config.NumberColumn(
                min_value=1, max_value=50, step=1, format="%d",
                help="Shortcut: number of people (including you) splitting it equally. Sets My share."),
            "Category": st.column_config.SelectboxColumn(options=categories, width="medium"),
            "Make recurring": st.column_config.CheckboxColumn(help="Project this payment forward in the forecast"),
            "Description": st.column_config.TextColumn(width="large"),
        },
        disabled=[c for c in df.columns if c not in ("Category", "Make recurring", "My share", "Split ÷")],
    )
    if not len(df):
        return

    cat_changes, share_changes, to_recur = pending_changes(df, edited)

    if not (len(cat_changes) or share_changes or len(to_recur)):
        return
    parts = [f"{len(cat_changes)} category change(s)" if len(cat_changes) else "",
             f"{len(share_changes)} share change(s)" if share_changes else "",
             f"{len(to_recur)} to make recurring ({cadence})" if len(to_recur) else ""]
    st.write(", ".join(p for p in parts if p) + ".")
    if st.button("Save changes", type="primary", key=f"{key}_save"):
        try:
            for txn_id, share in share_changes:
                set_share(conn, txn_id, share)
        except ValueError as e:
            st.error(str(e))
            return
        updated = sum(
            set_category(conn, int(r["id"]), r["Category"], remember=remember and r["Category"] != SETTLED_CATEGORY)
            for _, r in cat_changes.iterrows()
        )
        made = [recurring_from_transaction(conn, int(r["id"]), cadence) for _, r in to_recur.iterrows()]
        st.session_state[f"{key}_v"] = version + 1
        msg = [f"{updated} recategorized" if updated else "", f"{len(share_changes)} split" if share_changes else "",
               f"{len(made)} now recurring" if made else ""]
        st.toast("Saved: " + ", ".join(m for m in msg if m))
        st.rerun()
