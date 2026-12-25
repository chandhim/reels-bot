"""Jobs started from the dashboard. Each runs the reels-bot CLI in its own process.

A separate process keeps heavy models out of the dashboard, and the CLI takes the same file locks as the
scheduled tasks, so a job started here and a scheduled run never work on the same thing at once.
"""

from __future__ import annotations

import itertools
import os
import subprocess
import sys
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

LOG_TAIL_BYTES = 24_000
KEEP_JOBS = 20
MAX_PRODUCE_COUNT = 5
CLI = [sys.executable, "-m", "reels_bot.cli"]
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class JobKind:
    name: str
    label: str
    args: tuple[str, ...]


JOB_KINDS = {
    k.name: k
    for k in (
        JobKind("produce", "Make videos", ("produce",)),
        JobKind("publish-due", "Post what's due", ("publish-due",)),
        JobKind("collect-stats", "Collect stats", ("collect-stats",)),
        JobKind("cleanup", "Clean up old files", ("cleanup",)),
    )
}


class JobError(ValueError):
    """The job cannot start; the message says why."""


@dataclass
class Job:
    id: int
    kind: JobKind
    log: Path
    started_at: datetime
    process: subprocess.Popen[bytes] | None = None
    finished_at: datetime | None = None
    exit_code: int | None = None
    stopped: bool = False
    detail: str = ""
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def poll(self) -> None:
        with self._lock:
            if self.process is None or self.exit_code is not None:
                return
            code = self.process.poll()
            if code is not None:
                self.exit_code = code
                self.finished_at = datetime.now(UTC)

    @property
    def running(self) -> bool:
        self.poll()
        return self.exit_code is None

    def to_dict(self) -> dict[str, Any]:
        self.poll()
        return {
            "id": self.id,
            "kind": self.kind.name,
            "label": self.kind.label,
            "detail": self.detail,
            "started_at": self.started_at.isoformat(),
            "finished_at": self.finished_at.isoformat() if self.finished_at else None,
            "running": self.exit_code is None,
            "exit_code": self.exit_code,
            "stopped": self.stopped,
            "log": tail(self.log),
        }


def tail(path: Path, limit: int = LOG_TAIL_BYTES) -> str:
    if not path.exists():
        return ""
    with path.open("rb") as fh:
        size = fh.seek(0, os.SEEK_END)
        fh.seek(max(0, size - limit))
        data = fh.read()
    text = data.decode("utf-8", "replace")
    return text if size <= limit else text.split("\n", 1)[-1]


def kill_tree(process: subprocess.Popen[bytes]) -> None:
    """Stop the job and what it started (Node for Remotion, FFmpeg), not just the Python process."""
    if sys.platform == "win32":
        subprocess.run(
            ["taskkill", "/PID", str(process.pid), "/T", "/F"],
            capture_output=True,
            check=False,
            creationflags=NO_WINDOW,
        )
    else:
        process.terminate()


class JobRunner:
    def __init__(
        self,
        root: Path,
        log_dir: Path,
        cli: list[str] | None = None,
        launch: Callable[..., subprocess.Popen[bytes]] = subprocess.Popen,
    ) -> None:
        self.root = root
        self.log_dir = log_dir
        self.cli = cli or CLI
        self.launch = launch
        self.jobs: list[Job] = []
        self._ids = itertools.count(1)
        self._lock = threading.Lock()

    def start(self, kind_name: str, count: int | None = None) -> Job:
        kind = JOB_KINDS.get(kind_name)
        if kind is None:
            raise JobError(f"Unknown job: {kind_name}")
        args = list(kind.args)
        detail = ""
        if kind.name == "produce" and count is not None:
            if not 1 <= count <= MAX_PRODUCE_COUNT:
                raise JobError(f"Make between 1 and {MAX_PRODUCE_COUNT} videos at a time")
            args += ["--count", str(count)]
            detail = f"{count} video{'s' if count != 1 else ''}"
        with self._lock:
            if any(j.kind.name == kind.name and j.running for j in self.jobs):
                raise JobError(f"{kind.label} is already running")
            job_id = next(self._ids)
            self.log_dir.mkdir(parents=True, exist_ok=True)
            started = datetime.now(UTC)
            log = self.log_dir / f"{started:%Y%m%d-%H%M%S}-{kind.name}.log"
            job = Job(job_id, kind, log, started, detail=detail)
            env = {**os.environ, "REELS_BOT_HOME": str(self.root), "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8"}
            with log.open("wb") as out:
                job.process = self.launch(
                    [*self.cli, *args],
                    cwd=self.root,
                    env=env,
                    stdout=out,
                    stderr=subprocess.STDOUT,
                    stdin=subprocess.DEVNULL,
                    creationflags=NO_WINDOW,
                )
            self.jobs.insert(0, job)
            del self.jobs[KEEP_JOBS:]
        return job

    def stop(self, job_id: int) -> Job:
        job = next((j for j in self.jobs if j.id == job_id), None)
        if job is None:
            raise JobError("No such job")
        if job.running and job.process is not None:
            job.stopped = True
            kill_tree(job.process)
        return job

    def snapshot(self) -> list[dict[str, Any]]:
        return [j.to_dict() for j in self.jobs]
