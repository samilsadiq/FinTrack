"""The dashboard editor turns table edits into category, share and recurring changes."""

import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).parents[1] / "app"))
from txn_editor import pending_changes  # noqa: E402


def table(**overrides):
    df = pd.DataFrame({
        "id": [1, 2, 3], "Amount": [-800.0, -97.5, 25.0],
        "My share": pd.Series([None, 50.0, None], dtype="float64"),
        "Split ÷": pd.Series([None, None, None], dtype="Int64"),
        "Category": ["Travel", "Travel", "Travel"], "Make recurring": [False, False, False],
    })
    edited = df.copy()
    for col, values in overrides.items():
        edited[col] = pd.Series(values, dtype=df[col].dtype)
    return df, edited


def test_no_edits_no_changes():
    df, edited = table()
    cats, shares, recur = pending_changes(df, edited)
    assert len(cats) == 0 and shares == [] and len(recur) == 0


def test_split_typed_share_cleared_share():
    df, edited = table(**{"Split ÷": [4, None, None], "My share": [None, None, 10.0]})
    _, shares, _ = pending_changes(df, edited)
    assert shares == [(1, -20000), (2, None), (3, 1000)]


def test_category_and_recurring():
    df, edited = table(Category=["Travel", "Shopping", "Travel"], **{"Make recurring": [True, False, False]})
    cats, shares, recur = pending_changes(df, edited)
    assert list(cats["id"]) == [2] and list(recur["id"]) == [1] and shares == []
