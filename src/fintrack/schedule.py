"""Nightly sync via macOS launchd (a per-user LaunchAgent; no admin rights needed).

If the Mac is asleep at the scheduled time, launchd runs the missed job when it wakes.
If it is switched off, the next run's 3-day overlap window catches up anyway.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
from pathlib import Path

from fintrack.config import PROJECT_ROOT, Settings

LABEL = "com.fintrack.sync"


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def domain() -> str:
    return f"gui/{os.getuid()}"


def uv_path() -> str:
    found = shutil.which("uv")
    if not found:
        raise FileNotFoundError("`uv` not found on PATH; it is needed to run the sync.")
    return found


def render_plist(project_dir: Path, uv: str, logs_dir: Path, hour: int = 23, minute: int = 30) -> bytes:
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("time must be HH:MM in 24-hour format")
    return plistlib.dumps({
        "Label": LABEL,
        "ProgramArguments": [uv, "run", "--project", str(project_dir), "fintrack", "sync"],
        "WorkingDirectory": str(project_dir),
        "StartCalendarInterval": {"Hour": hour, "Minute": minute},
        "StandardOutPath": str(logs_dir / "launchd.out.log"),
        "StandardErrorPath": str(logs_dir / "launchd.err.log"),
        "EnvironmentVariables": {"PATH": f"{Path(uv).parent}:/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"},
        "RunAtLoad": False,
        "ProcessType": "Background",
        "LowPriorityIO": True,
    })


def _launchctl(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    return subprocess.run(["launchctl", *args], capture_output=True, text=True, check=check)


def install(settings: Settings, hour: int, minute: int) -> Path:
    """Write the LaunchAgent and load it. Re-running replaces an existing one (e.g. to change the time)."""
    settings.logs_dir.mkdir(parents=True, exist_ok=True)
    target = plist_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    _launchctl("bootout", f"{domain()}/{LABEL}", check=False)  # not loaded yet is fine
    target.write_bytes(render_plist(PROJECT_ROOT, uv_path(), settings.logs_dir, hour, minute))
    _launchctl("bootstrap", domain(), str(target))
    return target


def uninstall() -> bool:
    """Unload and delete the LaunchAgent. Returns False if it wasn't installed."""
    target = plist_path()
    _launchctl("bootout", f"{domain()}/{LABEL}", check=False)
    if target.exists():
        target.unlink()
        return True
    return False


def run_now() -> None:
    _launchctl("kickstart", f"{domain()}/{LABEL}")


def status() -> dict:
    """{'installed', 'loaded', 'time', 'last_exit', 'runs'} from the plist file and `launchctl print`."""
    target = plist_path()
    info: dict = {"installed": target.exists(), "loaded": False, "time": None, "last_exit": None, "runs": None}
    if target.exists():
        cal = plistlib.loads(target.read_bytes()).get("StartCalendarInterval", {})
        info["time"] = f"{cal.get('Hour', 0):02d}:{cal.get('Minute', 0):02d}"
    out = _launchctl("print", f"{domain()}/{LABEL}", check=False)
    if out.returncode == 0:
        info["loaded"] = True
        for line in out.stdout.splitlines():
            line = line.strip()
            if line.startswith("last exit code ="):
                info["last_exit"] = line.split("=", 1)[1].strip()
            elif line.startswith("runs ="):
                info["runs"] = line.split("=", 1)[1].strip()
    return info
