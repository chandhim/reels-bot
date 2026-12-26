"""The Windows scheduled tasks, seen and switched from Studio.

Reading them needs no rights. Turning them on or off runs scripts/install_tasks.ps1 as admin, so Windows shows
its own permission prompt and password dialog; Studio never sees the password.
"""

from __future__ import annotations

import os
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

TASKS = ("produce", "publish-due", "collect-stats", "cleanup")
INSTALL_COMMAND = "powershell -ExecutionPolicy Bypass -File scripts\\install_tasks.ps1"
SETUP_LOG = "schedule-setup.log"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
QUERY_TIMEOUT_S = 3
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


def _task(name: str) -> dict[str, Any]:
    missing = {"name": name, "installed": False, "status": "Not installed", "next_run": None}
    try:
        proc = subprocess.run(
            ["schtasks", "/Query", "/TN", f"\\ReelsBot\\{name}", "/FO", "LIST"],
            capture_output=True,
            text=True,
            timeout=QUERY_TIMEOUT_S,
            check=False,
            creationflags=NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return {**missing, "status": "Unknown"}
    if proc.returncode != 0:
        return missing
    pairs = (line.split(":", 1) for line in proc.stdout.splitlines() if ":" in line)
    fields = {key.strip().lower(): value.strip() for key, value in pairs}
    return {
        "name": name,
        "installed": True,
        "status": fields.get("status", "Ready"),
        "next_run": fields.get("next run time"),
    }


def _last_problem(root: Path) -> str:
    path = root / "data" / "logs" / SETUP_LOG
    if not path.is_file():
        return ""
    raw = path.read_bytes()
    text = raw.decode("utf-16" if raw[:2] in (b"\xff\xfe", b"\xfe\xff") else "utf-8-sig", errors="replace")
    failed = [line for line in text.splitlines() if line.startswith("FAILED:")]
    return failed[-1].removeprefix("FAILED:").strip()[:500] if failed else ""


def schedule_status(root: Path) -> dict[str, Any]:
    supported = os.name == "nt"
    tasks = (
        [_task(name) for name in TASKS]
        if supported
        else [{"name": n, "installed": False, "status": "N/A", "next_run": None} for n in TASKS]
    )
    return {
        "supported": supported,
        "installed_count": sum(1 for t in tasks if t["installed"]),
        "total": len(TASKS),
        "tasks": tasks,
        "install_command": INSTALL_COMMAND if supported else "Use cron / systemd timers on Linux/macOS",
        "problem": _last_problem(root),
    }


def _ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def switch_schedule(root: Path, turn_on: bool, produce_at: str, launch: Callable[..., Any] = subprocess.Popen) -> None:
    """Start the install script as admin and return; Windows asks the person at the PC to allow it."""
    if turn_on and not _TIME.match(produce_at):
        raise ValueError(f"The time to start making videos must look like 01:00, not {produce_at!r}")
    script = root / "scripts" / "install_tasks.ps1"
    if not script.is_file():
        raise ValueError(f"Not found: {script}")
    log = root / "data" / "logs" / SETUP_LOG
    log.unlink(missing_ok=True)
    args = f'-NoProfile -ExecutionPolicy Bypass -File "{script}" -LogPath "{log}"'
    args += f" -ProduceTime {produce_at}" if turn_on else " -Uninstall"
    command = f"Start-Process powershell -Verb RunAs -ArgumentList {_ps_quote(args)}"
    launch(["powershell", "-NoProfile", "-NonInteractive", "-Command", command], creationflags=NO_WINDOW)
