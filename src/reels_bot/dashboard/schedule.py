"""The Windows scheduled tasks (scripts/install_tasks.ps1), seen and switched from the dashboard.

Reading the tasks needs no rights. Turning them on or off runs the install script elevated, so Windows shows
its own admin prompt and the password dialog; the dashboard never sees the password.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

TASK_PATH = "\\ReelsBot\\"
NEVER_RAN_BEFORE_YEAR = 2000  # Task Scheduler reports 1999-11-30 for "never ran"
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
SETUP_LOG = "schedule-setup.log"
_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")

_STATUS_PS = (
    "$ErrorActionPreference='SilentlyContinue';"
    f"$tasks = @(Get-ScheduledTask -TaskPath '{TASK_PATH}');"
    "$rows = foreach ($t in $tasks) { $i = $t | Get-ScheduledTaskInfo;"
    " [pscustomobject]@{ name=$t.TaskName; state=[string]$t.State;"
    " last_run=$i.LastRunTime.ToString('o'); last_result=$i.LastTaskResult;"
    " next_run=$(if ($i.NextRunTime) { $i.NextRunTime.ToString('o') } else { '' }) } };"
    "ConvertTo-Json -InputObject @($rows) -Compress"
)

Runner = Callable[..., subprocess.CompletedProcess[str]]


def _ps_quote(text: str) -> str:
    return "'" + text.replace("'", "''") + "'"


def _when(value: str) -> str | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return None if parsed.year < NEVER_RAN_BEFORE_YEAR else parsed.isoformat()


def task_status(run: Runner = subprocess.run) -> dict[str, Any]:
    if sys.platform != "win32":
        return {"supported": False, "tasks": []}
    out = run(
        ["powershell", "-NoProfile", "-NonInteractive", "-Command", _STATUS_PS],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        creationflags=NO_WINDOW,
    )
    try:
        rows = json.loads(out.stdout or "[]")
    except ValueError:
        rows = []
    tasks = [
        {
            "name": str(r.get("name", "")),
            "state": str(r.get("state", "")),
            "last_run": _when(str(r.get("last_run") or "")),
            "last_result": r.get("last_result"),
            "next_run": _when(str(r.get("next_run") or "")),
        }
        for r in rows
        if isinstance(r, dict)
    ]
    return {"supported": True, "tasks": sorted(tasks, key=lambda t: t["name"])}


def switch_schedule(
    root: Path,
    turn_on: bool,
    produce_at: str,
    launch: Callable[..., Any] = subprocess.Popen,
) -> None:
    """Run install_tasks.ps1 as admin. Windows shows the UAC prompt; this returns straight away."""
    if turn_on and not _TIME.match(produce_at):
        raise ValueError(f"produce_at must look like 01:00, got {produce_at!r}")
    script = root / "scripts" / "install_tasks.ps1"
    log = root / "data" / "logs" / SETUP_LOG
    args = f'-NoProfile -ExecutionPolicy Bypass -File "{script}" -LogPath "{log}"'
    args += f" -ProduceTime {produce_at}" if turn_on else " -Uninstall"
    command = f"Start-Process powershell -Verb RunAs -ArgumentList {_ps_quote(args)}"
    launch(["powershell", "-NoProfile", "-NonInteractive", "-Command", command], creationflags=NO_WINDOW)


def setup_log(root: Path) -> str:
    path = root / "data" / "logs" / SETUP_LOG
    return path.read_text(encoding="utf-8", errors="replace")[-8000:] if path.exists() else ""
