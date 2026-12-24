"""Safe background job runner for triggering reels-bot CLI commands from the dashboard."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import threading
import uuid
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from reels_bot.ops.proc import kill_tree

ALLOWED_COMMANDS: dict[str, str] = {
    "produce": "Produce new video(s) into the queue",
    "make": "Make a video from your idea",
    "publish": "Post one video now",
    "retry": "Retry failed or rejected video(s)",
    "publish-due": "Publish queued video(s) whose slot has passed",
    "run-once": "Produce 1 video and publish immediately",
    "collect-stats": "Collect 48h/7d stats and update weekly report",
    "cleanup": "Delete expired work folders",
    "doctor": "Run full environment & setup diagnostics",
}

MAX_OUTPUT_LINES = 300
MAX_HISTORY = 25
MAX_RETRY_IDS = 25


def _positive_ids(value: Any, name: str) -> list[str]:
    if not isinstance(value, list) or not value or not all(type(i) is int and i > 0 for i in value):
        raise ValueError(f"{name} must be a non-empty list of numbers")
    return [str(i) for i in value]


def _now_iso() -> str:
    return datetime.now(UTC).replace(tzinfo=None).isoformat(timespec="seconds") + "Z"


@dataclass
class JobRecord:
    id: str
    command: str
    args: list[str]
    status: str = "running"  # running | succeeded | failed | cancelled
    started_at: str = field(default_factory=_now_iso)
    finished_at: str | None = None
    exit_code: int | None = None
    output: deque[str] = field(default_factory=lambda: deque(maxlen=MAX_OUTPUT_LINES))
    _proc: subprocess.Popen[str] | None = field(default=None, repr=False)

    def to_dict(self, *, include_output: bool = True) -> dict[str, Any]:
        return {
            "id": self.id,
            "command": self.command,
            "args": list(self.args),
            "label": ALLOWED_COMMANDS.get(self.command, self.command),
            "status": self.status,
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "exit_code": self.exit_code,
            "output": list(self.output) if include_output else [],
            "line_count": len(self.output),
        }


class JobRunner:
    """Runs allowlisted reels-bot CLI subcommands asynchronously with live output capture."""

    def __init__(self, project_root: Path, python_exe: str | None = None) -> None:
        self.project_root = project_root.resolve()
        self.python_exe = python_exe or sys.executable
        self._lock = threading.Lock()
        self._jobs: list[JobRecord] = []

    def _build_args(self, command: str, options: dict[str, Any]) -> list[str]:
        if command not in ALLOWED_COMMANDS:
            raise ValueError(f"Unsupported command: {command!r}")
        args = [command]
        if command == "produce":
            raw_count = options.get("count")
            if raw_count is not None:
                count = max(1, min(10, int(raw_count)))
                args.extend(["--count", str(count)])
        elif command == "retry":
            args.extend(_positive_ids(options.get("video_ids"), "video_ids")[:MAX_RETRY_IDS])
        elif command == "publish":
            args.extend(_positive_ids([options.get("video_id")], "video_id"))
        elif command == "make":
            args.extend(_positive_ids(options.get("idea_ids"), "idea_ids"))
            for name in ("format", "voice"):
                value = options.get(name)
                if value and not re.fullmatch(r"[a-z][a-z0-9_]{1,40}", str(value)):
                    raise ValueError(f"{name} is not valid")
                if value:
                    args.extend([f"--{name}", str(value)])
        elif command == "run-once":
            if options.get("publish_now", True):
                args.append("--publish-now")
        elif command == "doctor" and options.get("online"):
            args.append("--online")
        return args

    def start(self, command: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
        opts = options or {}
        cli_args = self._build_args(command, opts)

        with self._lock:
            for existing in self._jobs:
                if existing.status == "running" and existing.args == cli_args:
                    return {
                        "ok": False,
                        "error": f"'{' '.join(cli_args)}' is already running.",
                        "job": existing.to_dict(),
                    }

            job = JobRecord(id=uuid.uuid4().hex[:10], command=command, args=cli_args)
            env = dict(os.environ)
            env["REELS_BOT_HOME"] = str(self.project_root)
            env["PYTHONUNBUFFERED"] = "1"

            creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            proc = subprocess.Popen(
                [self.python_exe, "-m", "reels_bot.cli", *cli_args],
                cwd=str(self.project_root),
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                encoding="utf-8",
                errors="replace",
                bufsize=1,
                creationflags=creationflags,
                start_new_session=os.name != "nt",
            )
            job._proc = proc
            self._jobs.insert(0, job)
            if len(self._jobs) > MAX_HISTORY:
                self._jobs = self._jobs[:MAX_HISTORY]

        threading.Thread(target=self._pump_output, args=(job,), daemon=True).start()
        return {"ok": True, "message": f"Started '{command}' job.", "job": job.to_dict()}

    def _pump_output(self, job: JobRecord) -> None:
        proc = job._proc
        if proc is None:
            return
        try:
            if proc.stdout is not None:
                for line in proc.stdout:
                    with self._lock:
                        job.output.append(line.rstrip("\r\n"))
            code = proc.wait()
            with self._lock:
                job.exit_code = code
                job.finished_at = _now_iso()
                if job.status == "running":
                    job.status = "succeeded" if code == 0 else "failed"
                job._proc = None
        except Exception as exc:  # pragma: no cover - defensive boundary
            with self._lock:
                job.output.append(f"[runner error] {type(exc).__name__}: {exc}")
                job.status = "failed"
                job.finished_at = _now_iso()
                job._proc = None

    def cancel(self, job_id: str) -> dict[str, Any]:
        with self._lock:
            job = next((j for j in self._jobs if j.id == job_id), None)
            if job is None:
                return {"ok": False, "error": f"Job {job_id!r} not found."}
            if job.status != "running" or job._proc is None:
                return {"ok": False, "error": f"Job {job_id!r} is not running."}
            job.status = "cancelled"
            job.output.append("[cancelled by admin]")
            proc = job._proc
        kill_tree(proc)
        return {"ok": True, "message": f"Stopped '{job.command}' job."}

    def list_jobs(self) -> dict[str, Any]:
        with self._lock:
            running = [j.to_dict(include_output=True) for j in self._jobs if j.status == "running"]
            recent = [j.to_dict(include_output=True) for j in self._jobs[:10]]
        return {
            "running_count": len(running),
            "running": running,
            "recent": recent,
            "commands": [{"id": k, "label": v} for k, v in ALLOWED_COMMANDS.items()],
        }

    def stop_all(self) -> None:
        with self._lock:
            procs = [j._proc for j in self._jobs if j.status == "running" and j._proc is not None]
        for proc in procs:
            kill_tree(proc)
