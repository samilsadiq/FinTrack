"""Windows support: the parts that differ from macOS behave sensibly (runs on any OS)."""

from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).parents[1]


def test_schedule_is_macos_only(monkeypatch, settings):
    from fintrack import cli

    monkeypatch.setattr(cli.sys, "platform", "win32")
    with pytest.raises(SystemExit, match="macOS-only"):
        cli.cmd_schedule(settings, SimpleNamespace(action="install", at="23:30"))


def test_icici_password_hint_on_windows(monkeypatch):
    from fintrack.ingest import icici_pdf

    monkeypatch.setattr(icici_pdf.sys, "platform", "win32")
    monkeypatch.delenv("ICICI_STATEMENT_PASSWORD", raising=False)
    monkeypatch.setattr(icici_pdf.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
    with pytest.raises(icici_pdf.StatementError, match="ICICI_STATEMENT_PASSWORD"):
        icici_pdf.get_password()
    monkeypatch.setenv("ICICI_STATEMENT_PASSWORD", "from-env")
    assert icici_pdf.get_password() == "from-env"


def test_utf8_files_round_trip(settings):
    """Accented names survive on Windows, whose default text encoding isn't UTF-8."""
    from datetime import date

    from fintrack import pending
    from fintrack.ingest.models import ParsedTxn

    pending.save_account(settings, "sg", [ParsedTxn(date(2026, 11, 27), 1000, "EUR", "CAFÉ DE LA GARE — ÉTÉ")])
    assert pending.load(settings)["sg"][0]["description"] == "CAFÉ DE LA GARE — ÉTÉ"
    raw = (settings.data_dir / "pending.json").read_bytes().decode("utf-8")
    assert "CAFÉ" in raw


@pytest.mark.parametrize("name", ["finance_dashboard.ps1", "install_shortcut.ps1"])
def test_powershell_scripts_are_plain_ascii(name):
    """Windows PowerShell 5.1 misreads non-ASCII characters in BOM-less scripts."""
    text = (ROOT / "scripts" / name).read_bytes()
    assert all(b < 128 for b in text), name


def test_dashboard_script_watches_the_right_port():
    text = (ROOT / "scripts" / "finance_dashboard.ps1").read_text()
    assert "$Port = 8501" in text and "$IdleLimit = 15" in text and "fintrack sync" in text
    assert "-State Established" in text and "Stop-Process" in text
