"""Why videos fail, how they are retried, and how a run reports its progress."""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from reels_bot.dashboard import DashboardData, JobRunner, create_server
from reels_bot.db.models import VideoState, utcnow
from reels_bot.ops.proc import kill_tree, pid_alive
from reels_bot.ops.progress import (
    PROGRESS_KEY,
    STAGES,
    STALE_AFTER_S,
    Progress,
    percent_for,
    read_last_run,
    read_progress,
)
from reels_bot.ops.scheduler import file_lock
from reels_bot.qa import checks
from reels_bot.recovery import NotRetryable, diagnose, reset_for_retry
from reels_bot.render.remotion import parse_progress
from tests.conftest import Env
from tests.fakes import FakeRenderer, FakeSource, candidates

LOW_SCORE = {
    "hook": 8,
    "clarity": 8,
    "usefulness": 8,
    "visual": 2,
    "reasons": {"hook": "ok", "clarity": "ok", "usefulness": "ok", "visual": "blank gray area"},
}


class BrokenRenderer(FakeRenderer):
    def render(self, composition: str, props_path: Path, out_path: Path, on_progress: object = None) -> None:
        raise RuntimeError("renderer crashed")


def _one_idea(env: Env) -> None:
    env.sources = [FakeSource("hackernews", candidates(1))]


# ------------------------------------------------------------------ retry


def test_crashed_video_retries_from_last_finished_step(env: Env) -> None:
    _one_idea(env)
    failed = env.app(renderer=BrokenRenderer()).produce(count=1)[-1]
    assert failed.state == VideoState.FAILED.value
    scripts = env.llm.calls["script"]

    [video] = env.app().retry([failed.id])

    assert video.state == VideoState.QUEUED.value
    assert env.llm.calls["script"] == scripts, "the finished script is kept"
    assert video.last_error is None and video.attempts == 0


def test_retry_goes_back_further_when_files_were_cleaned_up(env: Env) -> None:
    _one_idea(env)
    failed = env.app(renderer=BrokenRenderer()).produce(count=1)[-1]
    for asset in env.repo.assets(failed.id, "recording"):
        Path(asset.path).unlink()

    assert reset_for_retry(env.repo, failed.id).state == VideoState.SCRIPTED.value


def test_video_rejected_by_the_judge_explains_itself_and_gets_a_new_script(env: Env) -> None:
    _one_idea(env)
    env.llm.judge_queue = [LOW_SCORE, LOW_SCORE]
    rejected = env.app().produce(count=1)[-1]
    assert rejected.state == VideoState.REJECTED.value
    assert "blank gray area" in (rejected.reject_reason or "")
    diagnosis = diagnose(rejected, env.repo.gate_scores(rejected.id))
    assert diagnosis is not None and "blank gray area" in diagnosis.reason
    scripts = env.llm.calls["script"]

    [video] = env.app().retry([rejected.id])

    assert video.state == VideoState.QUEUED.value
    assert env.llm.calls["script"] == scripts + 1
    assert any("blank gray area" in p for p in env.llm.prompts if p.startswith("You write scripts"))


def test_queued_video_cannot_be_retried(env: Env) -> None:
    _one_idea(env)
    video = env.app().produce(count=1)[-1]
    with pytest.raises(NotRetryable):
        reset_for_retry(env.repo, video.id)
    assert env.app().retry([video.id, 999]) == []
    assert env.repo.get_video(video.id).state == VideoState.QUEUED.value


@pytest.mark.parametrize(
    ("state", "error", "reject", "action", "title"),
    [
        ("failed", "npx is not on PATH; install Node 20+", None, "doctor", "missing"),
        ("failed", "daily limit of 200 calls reached", None, "wait", "limit"),
        ("failed", "RemoteProtocolError: Server disconnected", None, "retry", "connection"),
        ("failed", None, None, "retry", "crashed"),
        ("rejected", None, "QA: too much silence", "retry", "technical checks"),
        ("rejected", None, "unsupported claim after rewrite: It is free", "retry", "does not"),
        ("rejected", None, "captcha or bot check", "skip", "cannot be recorded"),
        ("rejected", "Timeout 30000ms", "failed 3 times", "retry", "connection"),
        ("voiced", None, None, "retry", "Stopped"),
    ],
)
def test_every_problem_has_a_reason_and_a_next_step(
    state: str, error: str | None, reject: str | None, action: str, title: str
) -> None:
    video: Any = SimpleNamespace(id=1, state=state, last_error=error, reject_reason=reject)
    diagnosis = diagnose(video, [])
    assert diagnosis is not None
    assert diagnosis.action == action and title in diagnosis.title
    assert diagnosis.reason and diagnosis.next_step and diagnosis.action_label


def test_healthy_videos_need_no_attention() -> None:
    for state in ("queued", "posted"):
        video: Any = SimpleNamespace(id=1, state=state, last_error=None, reject_reason=None)
        assert diagnose(video, []) is None
    working: Any = SimpleNamespace(id=1, state="voiced", last_error=None, reject_reason=None)
    assert diagnose(working, [], running=True) is None


# --------------------------------------------------------------- progress


def test_percent_rises_through_the_stages() -> None:
    assert sum(s.weight for s in STAGES) == 100
    values = [percent_for(s.state, f) for s in STAGES for f in (0.0, 0.5, 1.0)]
    assert values == sorted(values) and values[0] == 0 and values[-1] == 100


def test_run_reports_progress_and_result(env: Env) -> None:
    _one_idea(env)
    seen: list[dict[str, Any]] = []

    class Spy(FakeRenderer):
        def render(self, *args: Any, **kwargs: Any) -> None:
            super().render(*args, **kwargs)
            seen.append(read_progress(env.repo) or {})

    video = env.app(renderer=Spy()).produce(count=1)[-1]

    assert seen[0]["video_id"] == video.id and seen[0]["stage"] == "render"
    assert seen[0]["percent"] >= percent_for(VideoState.BROLL_READY.value)
    assert read_progress(env.repo) is None, "nothing is running afterwards"
    last = read_last_run(env.repo)
    assert last is not None and last["error"] is None
    assert last["results"] == [{"video_id": video.id, "state": "queued", "reason": None}]


def test_scoring_ideas_is_not_shown_as_work_on_the_last_video(env: Env) -> None:
    _one_idea(env)
    failed = env.app(renderer=BrokenRenderer()).produce(count=1)[-1]
    assert failed.state == VideoState.FAILED.value
    env.repo.add_idea(name="Next", url="https://next.example/", domain="next.example", source="manual", source_score=0)
    app = env.app()
    seen: list[dict[str, Any]] = []
    load = app.s.pages.load

    def spy(url: str) -> Any:
        seen.append(read_progress(env.repo) or {})
        return load(url)

    app.s.pages.load = spy  # type: ignore[method-assign]
    app.produce(count=1)

    scoring = next(p for p in seen if p["detail"].startswith("Scoring"))
    assert scoring["video_id"] is None and scoring["percent"] == 0
    assert "stage" not in scoring and scoring["phase"] == "ideas"


def test_progress_of_a_dead_run_is_ignored(env: Env) -> None:
    progress = Progress(env.repo)
    progress.start_run("Producing videos")
    try:
        assert read_progress(env.repo) is not None
        assert read_progress(env.repo, utcnow() + timedelta(seconds=STALE_AFTER_S + 5)) is None
        env.repo.kv_set(PROGRESS_KEY, {**env.repo.kv_get(PROGRESS_KEY), "pid": _dead_pid()})
        assert read_progress(env.repo) is None, "stopped a moment ago"
    finally:
        progress.finish_run()


def test_remotion_progress_lines() -> None:
    assert parse_progress("Bundling 40%") is None
    half = parse_progress("Rendered 450/900, time remaining: 20s")
    encoded = parse_progress("Encoded 900/900")
    assert half is not None and half[0] == pytest.approx(0.45)
    assert encoded is not None and encoded[0] == pytest.approx(1.0)


# ------------------------------------------------------- processes and locks


def _dead_pid() -> int:
    proc = subprocess.Popen([sys.executable, "-c", "pass"])
    proc.wait()
    return proc.pid


def test_lock_left_by_a_stopped_run_is_replaced(tmp_path: Path) -> None:
    lock = tmp_path / "produce.lock"
    lock.write_text(json.dumps({"pid": _dead_pid()}), encoding="utf-8")
    with file_lock(lock):
        assert lock.exists()
    assert not lock.exists()


def test_kill_tree_stops_the_children_too() -> None:
    code = (
        "import subprocess,sys,time;"
        "p=subprocess.Popen([sys.executable,'-c','import time;time.sleep(60)']);"
        "print(p.pid,flush=True);time.sleep(60)"
    )
    proc = subprocess.Popen(
        [sys.executable, "-c", code], stdout=subprocess.PIPE, text=True, start_new_session=sys.platform != "win32"
    )
    assert proc.stdout is not None
    child = int(proc.stdout.readline())
    assert pid_alive(child)
    kill_tree(proc)
    proc.wait(timeout=10)
    deadline = time.monotonic() + 10
    while pid_alive(child) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not pid_alive(child)


# ---------------------------------------------------------- caption matching


def test_transcriber_spelling_does_not_reject_a_good_video() -> None:
    said = "The nanocodec project has 104 stars and keeps 95% of the quality."
    heard = "The nano codec project has one hundred four stars and keeps ninety five percent of the quality."
    assert checks.transcript_problems(heard, said) == []


def test_missing_or_wrong_words_still_fail() -> None:
    said = "It drafts a clear reply from a few short notes so your busy inbox stops eating your whole morning."
    assert checks.transcript_problems("It drafts a clear reply from a few short notes.", said)
    assert checks.transcript_problems(
        "The weather in the mountains was cold and the river had frozen over during a long winter night.", said
    )


# ----------------------------------------------------------------- dashboard


@contextmanager
def _client(env: Env, runner: JobRunner) -> Iterator[httpx.Client]:
    data = DashboardData(env.services().settings, env.repo)
    server = create_server(data, host="127.0.0.1", port=0, jobs=runner)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", timeout=5.0) as client:
            yield client
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


class RecordingRunner(JobRunner):
    """Checks the arguments like the real one, but starts nothing."""

    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.started: list[list[str]] = []

    def start(self, command: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
        self.started.append(self._build_args(command, options or {}))
        return {"ok": True}


def test_retry_button_starts_a_run(env: Env) -> None:
    _one_idea(env)
    failed = env.app(renderer=BrokenRenderer()).produce(count=1)[-1]
    runner = RecordingRunner(env.tmp)
    with _client(env, runner) as client:
        url = "/api/actions/retry-video"
        assert client.post(url, json={"video_ids": [failed.id]}).status_code == 200
        assert runner.started == [["retry", str(failed.id)]]
        assert client.post(url, json={"video_ids": [999]}).status_code == 409
        for bad in ([], ["1; rm"], [True], [-1], None):
            assert client.post(url, json={"video_ids": bad}).status_code in (400, 409)
        assert len(runner.started) == 1
        assert client.get("/live.js").status_code == 200


def test_dashboard_shows_live_run_and_refuses_a_second_one(env: Env) -> None:
    runner = RecordingRunner(env.tmp)
    progress = Progress(env.repo)
    with _client(env, runner) as client:
        assert client.get("/api/jobs").json()["progress"] is None
        progress.start_run("Producing videos")
        try:
            assert client.get("/api/jobs").json()["progress"]["title"] == "Producing videos"
            assert client.post("/api/actions/run-job", json={"command": "produce"}).status_code == 409
        finally:
            progress.finish_run()
        assert client.post("/api/actions/run-job", json={"command": "produce"}).status_code == 200
        assert client.get("/api/jobs").json()["last_run"]["results"] == []
