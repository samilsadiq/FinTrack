"""Scheduling tests. launchctl and the LaunchAgents folder are faked: nothing touches the real system."""

import plistlib
import subprocess
from pathlib import Path

import pytest

from fintrack import schedule
from fintrack.sync import SyncAlreadyRunning, sync_lock


@pytest.mark.skipif(__import__("os").name == "nt", reason="macOS-only launchd plist (POSIX paths)")
def test_render_plist(tmp_path):
    project = Path("/Users/someone/Claude Projects/Finance tracker")   # path with spaces
    data = plistlib.loads(schedule.render_plist(project, "/opt/bin/uv", tmp_path / "logs", 23, 30))
    assert data["Label"] == "com.fintrack.sync"
    assert data["ProgramArguments"] == ["/opt/bin/uv", "run", "--project", str(project), "fintrack", "sync"]
    assert data["WorkingDirectory"] == str(project)
    assert data["StartCalendarInterval"] == {"Hour": 23, "Minute": 30}
    assert data["StandardErrorPath"] == str(tmp_path / "logs" / "launchd.err.log")
    assert data["RunAtLoad"] is False
    assert data["EnvironmentVariables"]["PATH"].startswith("/opt/bin:")


@pytest.mark.parametrize("hour,minute", [(24, 0), (-1, 0), (12, 60)])
def test_render_plist_rejects_bad_time(tmp_path, hour, minute):
    with pytest.raises(ValueError):
        schedule.render_plist(tmp_path, "/opt/bin/uv", tmp_path, hour, minute)


@pytest.fixture
def fake_launchd(tmp_path, monkeypatch):
    calls = []
    agent = tmp_path / "LaunchAgents" / "com.fintrack.sync.plist"

    def fake(*args, check=True):
        calls.append(args)
        loaded = args[0] == "print" and agent.exists()
        out = "\tstate = waiting\n\truns = 2\n\tlast exit code = 0\n" if loaded else ""
        return subprocess.CompletedProcess(["launchctl", *args], 0 if loaded or args[0] != "print" else 113, out, "")

    monkeypatch.setattr(schedule, "plist_path", lambda: agent)
    monkeypatch.setattr(schedule, "_launchctl", fake)
    monkeypatch.setattr(schedule, "uv_path", lambda: "/opt/bin/uv")
    monkeypatch.setattr(schedule, "domain", lambda: "gui/501")
    return calls, agent


def test_install_status_uninstall(fake_launchd, settings):
    calls, agent = fake_launchd
    assert schedule.status()["installed"] is False

    calls.clear()
    path = schedule.install(settings, 22, 15)
    assert path == agent and agent.exists()
    assert calls == [("bootout", "gui/501/com.fintrack.sync"),        # replaces any older copy first
                     ("bootstrap", "gui/501", str(agent))]

    info = schedule.status()
    assert info == {"installed": True, "loaded": True, "time": "22:15", "last_exit": "0", "runs": "2"}

    assert schedule.uninstall() is True and not agent.exists()
    assert schedule.uninstall() is False


def test_sync_lock_prevents_overlap(settings):
    with sync_lock(settings):
        with pytest.raises(SyncAlreadyRunning):
            with sync_lock(settings):
                pass
    with sync_lock(settings):   # released afterwards
        pass
