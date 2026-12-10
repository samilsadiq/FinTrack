"""Pending payments are stored apart, replaced on every sync, and never touch the transactions table."""

import json
import os
from datetime import date

from fintrack import pending
from fintrack.ingest.models import ParsedTxn


def test_save_replaces_per_account(settings):
    pending.save_account(settings, "sg", [ParsedTxn(date(2026, 1, 15), 123450, "EUR", "ACME CORP SALAIRE")])
    pending.save_account(settings, "revolut", [ParsedTxn(date(2026, 1, 15), -999, "EUR", "STREAMING SERVICE")])
    got = pending.load(settings)
    assert [p["amount_minor"] for p in got["sg"]] == [123450] and got["revolut"][0]["amount_minor"] == -999
    pending.save_account(settings, "sg", [])                      # booked now: drops off, Revolut untouched
    got = pending.load(settings)
    assert got["sg"] == [] and len(got["revolut"]) == 1
    path = settings.data_dir / "pending.json"
    assert "updated" in json.loads(path.read_text(encoding="utf-8"))
    if os.name != "nt":                                           # Windows has no owner-only file modes
        assert oct(path.stat().st_mode & 0o777) == "0o600"


def test_load_missing_or_broken(settings):
    assert pending.load(settings) == {}
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    (settings.data_dir / "pending.json").write_text("{not json")
    assert pending.load(settings) == {}
