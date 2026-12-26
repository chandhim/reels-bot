"""Live production progress, kept in the database so Studio can show any run (its own or a scheduled one)."""

from __future__ import annotations

import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from reels_bot.db.models import Video, VideoState, utcnow
from reels_bot.db.repo import Repo
from reels_bot.ops.proc import pid_alive

PROGRESS_KEY = "progress"
LAST_RUN_KEY = "last_run"
HEARTBEAT_S = 5.0
STALE_AFTER_S = 30.0  # no heartbeat for this long means the run died or was stopped
MIN_WRITE_GAP_S = 0.5  # the renderer reports every frame; do not write that often


@dataclass(frozen=True)
class Stage:
    state: str  # the state a video is in while this stage runs
    key: str
    label: str
    weight: int  # share of the total time, measured on real runs; weights add up to 100


STAGES: tuple[Stage, ...] = (
    Stage(VideoState.IDEA_SELECTED.value, "script", "Script", 5),
    Stage(VideoState.SCRIPTED.value, "record", "Record", 9),
    Stage(VideoState.RECORDED.value, "voice", "Voice", 9),
    Stage(VideoState.VOICED.value, "broll", "B-roll", 20),
    Stage(VideoState.BROLL_READY.value, "render", "Render", 50),
    Stage(VideoState.RENDERED.value, "check", "Check", 6),
    Stage(VideoState.CHECKED.value, "queue", "Queue", 1),
)
# What a run reports about the video it is working on; dropped when that video is done.
_VIDEO_FIELDS = frozenset({"video_started_at", "stage", "stage_label", "state", "stage_started_at"})
_NO_VIDEO: dict[str, Any] = {"phase": "ideas", "video_id": None, "percent": 0}
_INDEX = {stage.state: i for i, stage in enumerate(STAGES)}


def percent_for(state: str, fraction: float = 0.0) -> int:
    """Overall percent for a video that is `fraction` (0..1) of the way through the stage it is in."""
    index = _INDEX.get(state)
    if index is None:
        return 0
    done = sum(stage.weight for stage in STAGES[:index])
    return round(done + STAGES[index].weight * min(1.0, max(0.0, fraction)))


def _iso(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds") + "Z"


class Progress:
    """Records what a run is doing. Reporting problems never stop a run."""

    def __init__(self, repo: Repo, echo: Callable[[str], None] | None = None) -> None:
        self.repo = repo
        self.echo = echo or (lambda _line: None)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._data: dict[str, Any] = {}
        self._results: list[dict[str, Any]] = []
        self._last_write = 0.0

    # ------------------------------------------------------------------ run
    def start_run(self, title: str) -> None:
        now = _iso(utcnow())
        self._results = []
        self._data = {
            "title": title,
            "pid": os.getpid(),
            **_NO_VIDEO,
            "detail": "Getting ready",
            "started_at": now,
        }
        self._write(force=True)
        self._stop.clear()
        self._thread = threading.Thread(target=self._beat, daemon=True)
        self._thread.start()
        self.echo(title)

    def finish_run(self, error: str | None = None) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=HEARTBEAT_S)
            self._thread = None
        with self._lock:
            started = self._data.get("started_at")
            self._data = {}
            self.repo.kv_set(PROGRESS_KEY, None)
            self.repo.kv_set(
                LAST_RUN_KEY,
                {"started_at": started, "finished_at": _iso(utcnow()), "error": error, "results": self._results},
            )

    # ---------------------------------------------------------------- steps
    def note(self, detail: str) -> None:
        """Work that belongs to no video yet, such as looking for ideas."""
        self._update(force=True, detail=detail)
        self.echo(detail)

    def stage(self, video: Video) -> None:
        index = _INDEX.get(video.state)
        if index is None:
            return
        stage = STAGES[index]
        changed_video = self._data.get("video_id") != video.id
        extra: dict[str, Any] = {}
        if changed_video:
            extra = {"video_id": video.id, "video_started_at": _iso(utcnow())}
        self._update(
            force=True,
            phase="video",
            stage=stage.key,
            stage_label=stage.label,
            state=video.state,
            percent=percent_for(video.state),
            stage_started_at=_iso(utcnow()),
            detail=f"{stage.label} started",
            **extra,
        )
        self.echo(f"video {video.id}: {stage.label} (step {index + 1} of {len(STAGES)})")

    def step(self, fraction: float, detail: str) -> None:
        """Progress inside the current stage."""
        percent = percent_for(str(self._data.get("state", "")), fraction)
        self._update(percent=percent, detail=detail)

    def video_done(self, video: Video) -> None:
        reason = video.reject_reason or video.last_error
        self._results.append({"video_id": video.id, "state": video.state, "reason": reason})
        self._leave_video(f"Finished with video #{video.id}")
        self.echo(f"video {video.id}: {video.state}" + (f" - {reason}" if reason else ""))

    # ------------------------------------------------------------- internals
    def _leave_video(self, detail: str) -> None:
        """The run goes on, but no longer with this video, so stop showing it as being worked on."""
        with self._lock:
            if not self._data:
                return
            kept = {key: value for key, value in self._data.items() if key not in _VIDEO_FIELDS}
            self._data = {**kept, **_NO_VIDEO, "detail": detail}
        self._write(force=True)

    def _update(self, *, force: bool = False, **fields: Any) -> None:
        with self._lock:
            if not self._data:
                return  # not inside a run (tests, one-off calls)
            self._data = {**self._data, **fields}
        self._write(force=force)

    def _write(self, *, force: bool = False) -> None:
        with self._lock:
            if not self._data or (not force and time.monotonic() - self._last_write < MIN_WRITE_GAP_S):
                return
            self._last_write = time.monotonic()
            try:
                self.repo.kv_set(PROGRESS_KEY, {**self._data, "updated_at": _iso(utcnow())})
            except Exception as exc:  # a busy database must not fail the video
                self.echo(f"(progress not saved: {type(exc).__name__})")

    def _beat(self) -> None:
        while not self._stop.wait(HEARTBEAT_S):
            self._write(force=True)


def read_progress(repo: Repo, now: datetime | None = None) -> dict[str, Any] | None:
    """The run in progress, or None when nothing is running."""
    data = repo.kv_get(PROGRESS_KEY)
    if not isinstance(data, dict) or "updated_at" not in data:
        return None
    age = ((now or utcnow()) - datetime.fromisoformat(str(data["updated_at"]).removesuffix("Z"))).total_seconds()
    if age > STALE_AFTER_S or not pid_alive(int(data.get("pid", 0))):  # stopped runs vanish at once
        return None
    return {**data, "stages": [{"key": s.key, "label": s.label} for s in STAGES]}


def read_last_run(repo: Repo) -> dict[str, Any] | None:
    data = repo.kv_get(LAST_RUN_KEY)
    return data if isinstance(data, dict) else None
