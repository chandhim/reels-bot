"""Steering the process by hand: videos, ideas, approvals, runs and settings."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from reels_bot.config import AppConfig, ConfigError
from reels_bot.control import (
    ControlError,
    VideoControl,
    add_idea,
    request_stop,
    set_idea_status,
)
from reels_bot.dashboard import DashboardData, JobRunner, create_server
from reels_bot.db.models import Video, VideoState, utcnow
from reels_bot.ops.progress import Progress
from reels_bot.ops.settings_edit import SETTINGS, read_settings, save_settings
from reels_bot.recovery import diagnose
from tests.conftest import ROOT, Env, base_config
from tests.fakes import FakeSource, candidates

LOW_SCORE = {
    "hook": 8,
    "clarity": 8,
    "usefulness": 8,
    "visual": 2,
    "reasons": {"hook": "ok", "clarity": "ok", "usefulness": "ok", "visual": "blank gray area"},
}


def _control(env: Env) -> VideoControl:
    return VideoControl(env.repo, env.config)


def _queued(env: Env) -> Video:
    video = env.app().produce(count=1)[-1]
    assert video.state == VideoState.QUEUED.value
    return video


def _rejected(env: Env) -> Video:
    env.sources = [FakeSource("hackernews", candidates(1))]
    env.llm.judge_queue = [LOW_SCORE, LOW_SCORE]
    video = env.app().produce(count=1)[-1]
    assert video.state == VideoState.REJECTED.value
    return video


def _script(video: Video) -> dict[str, Any]:
    script: dict[str, Any] = json.loads(video.script_json or "{}")
    return script


# --------------------------------------------------------------- choosing work


def test_make_uses_the_chosen_idea_format_and_voice(env: Env) -> None:
    env.config = base_config(formats=["tool_spotlight"])
    idea = add_idea(env.repo, "example-tool.com/start", "Example Tool")

    video = env.app().make([idea.id], "hidden_feature", "am_michael")

    assert (video.state, video.idea_id, video.format) == (VideoState.QUEUED.value, idea.id, "hidden_feature")
    assert video.voice == "am_michael"
    assert env.repo.get_idea(idea.id).status == "selected"
    assert "score" not in env.llm.calls, "a chosen idea is not scored"


def test_make_needs_the_right_number_of_ideas(env: Env) -> None:
    idea = add_idea(env.repo, "https://one.com")
    for ids, fmt in (([idea.id], "tool_vs_tool"), ([idea.id, idea.id], "tool_vs_tool"), ([999], "tool_spotlight")):
        with pytest.raises(ControlError):
            env.app().make(ids, fmt)
    assert env.repo.videos_in(list(VideoState)) == []


@pytest.mark.parametrize(
    "url", ["", "nonsense", "file:///c:/x.com", "http://127.0.0.1/a", "http://localhost", "a b.com"]
)
def test_bad_idea_addresses_are_refused(env: Env, url: str) -> None:
    with pytest.raises(ControlError):
        add_idea(env.repo, url)


def test_idea_can_be_skipped_and_restored_but_not_after_use(env: Env) -> None:
    idea = add_idea(env.repo, "https://www.one.com")
    assert idea.domain == "one.com"
    with pytest.raises(ControlError):
        add_idea(env.repo, "one.com/again")
    set_idea_status(env.repo, idea.id, "skipped")
    assert env.repo.get_idea(idea.id).skip_reason == "skipped by you"
    set_idea_status(env.repo, idea.id, "new")
    assert env.repo.get_idea(idea.id).skip_reason is None
    env.app().make([idea.id], "tool_spotlight")
    with pytest.raises(ControlError):
        set_idea_status(env.repo, idea.id, "new")


def test_stop_after_video_ends_the_run_early(env: Env) -> None:
    app = env.app()
    original = app.producer.advance

    def advance(video_id: int) -> Video:
        request_stop(env.repo, True)
        return original(video_id)

    app.producer.advance = advance  # type: ignore[method-assign]
    assert len(app.produce(count=3)) == 1
    assert len(env.app().produce(count=2)) == 2, "the next run is not affected"


# ------------------------------------------------------------- script approval


def test_script_waits_for_approval_and_retry_films_it(env: Env) -> None:
    env.config = base_config(review_scripts=True)
    video = env.app().produce(count=1)[-1]
    assert video.state == VideoState.SCRIPTED.value and not env.recorder.calls
    held = _control(env).options(video)["held"]
    diagnosis = diagnose(video, [], held=held)
    assert held and diagnosis is not None and diagnosis.action == "review"

    assert env.app().producer.resume_unfinished() == [], "an automatic run does not film it"

    [filmed] = env.app().retry([video.id])
    assert filmed.state == VideoState.QUEUED.value
    assert env.llm.calls["script"] == 1
    assert not _control(env).options(filmed)["held"]


def test_editing_the_words_films_again_and_keeps_them(env: Env) -> None:
    video = _queued(env)
    hook = "My own opening line for this tool"

    assert _control(env).save_script(video.id, {"hook": hook}) == "record"
    env.llm.judge_queue = [LOW_SCORE]
    [redone] = env.app().retry([video.id])

    assert env.llm.calls["script"] == 1, "the reviewer must not replace a script written by hand"
    assert redone.state == VideoState.REJECTED.value
    assert _script(redone)["hook"] == hook
    assert "with your script" in (redone.reject_reason or "")


@pytest.mark.parametrize(
    ("change", "step"),
    [
        ({"caption": "A new caption."}, None),
        ({"broll_queries": ["city street", "coffee cup"]}, "broll"),
        ({"points": [{"on_screen_text": "New words"}, {}, {}]}, "render"),
        ({"points": [{"tool_index": 2}, {}, {}]}, None),
    ],
)
def test_script_edit_rebuilds_only_what_changed(env: Env, change: dict[str, Any], step: str | None) -> None:
    video = _queued(env)
    assert _control(env).save_script(video.id, change) == step
    assert (env.repo.get_video(video.id).state == VideoState.QUEUED.value) == (step is None)


@pytest.mark.parametrize(
    "change",
    [{"hook": "word " * 13}, {"points": []}, {"points": "x"}, {"title": ""}, {"caption": "This is insane"}],
)
def test_bad_script_edits_change_nothing(env: Env, change: dict[str, Any]) -> None:
    video = _queued(env)
    with pytest.raises(ControlError):
        _control(env).save_script(video.id, change)
    after = env.repo.get_video(video.id)
    assert (after.state, after.script_json) == (video.state, video.script_json)


# ---------------------------------------------------------------- one video


def test_restart_from_a_step_keeps_the_earlier_work(env: Env) -> None:
    video = _queued(env)
    recordings = len(env.recorder.calls)
    _control(env).restart(video.id, "voice", voice="af_bella")

    [redone] = env.app().retry([video.id])

    assert (redone.state, redone.voice) == (VideoState.QUEUED.value, "af_bella")
    assert len(env.recorder.calls) == recordings and env.llm.calls["script"] == 1


def test_new_script_follows_your_note(env: Env) -> None:
    video = _queued(env)
    _control(env).restart(video.id, "script", note="Focus on the free plan")
    env.app().retry([video.id])
    assert any("Focus on the free plan" in p for p in env.llm.prompts if p.startswith("You write scripts"))


def test_restart_refuses_missing_files_running_and_posted_videos(env: Env) -> None:
    video = _queued(env)
    control = _control(env)
    with pytest.raises(ControlError, match="right now"):
        control.restart(video.id, "render", running_id=video.id)
    for kind in ("recording", "render"):
        for asset in env.repo.assets(video.id, kind):
            Path(asset.path).unlink()
    with pytest.raises(ControlError, match="earlier step"):
        control.restart(video.id, "render")
    env.repo.transition(video.id, VideoState.POSTED)
    with pytest.raises(ControlError, match="already posted"):
        control.restart(video.id, "script")
    assert control.options(env.repo.get_video(video.id))["steps"] == []


def test_low_score_can_be_overruled(env: Env) -> None:
    video = _rejected(env)
    control = _control(env)
    assert control.options(video)["can_queue"]
    slot = control.queue_anyway(video.id, 1)
    after = env.repo.get_video(video.id)
    assert (after.state, after.slot_at, after.reject_reason) == (VideoState.QUEUED.value, slot, None)
    assert slot > utcnow()


def test_technical_failure_cannot_be_queued(env: Env) -> None:
    video = _rejected(env)
    env.repo.update_video(video.id, reject_reason="QA: silent audio")
    with pytest.raises(ControlError):
        _control(env).queue_anyway(video.id, 1)


def test_removed_video_stays_out_and_can_come_back(env: Env) -> None:
    video = _queued(env)
    control = _control(env)
    control.discard(video.id, "not my style")
    removed = env.repo.get_video(video.id)
    assert removed.reject_reason == "removed by you: not my style"
    assert diagnose(removed, []) is None, "nothing left to fix"
    control.queue_anyway(video.id, 1)
    assert env.repo.get_video(video.id).state == VideoState.QUEUED.value


# ------------------------------------------------------------------- posting


def test_posting_waits_for_approval(env: Env) -> None:
    env.config = base_config(require_approval=True)
    video = _queued(env)
    env.clock.now = video.slot_at + timedelta(minutes=5)
    assert env.app().publish_due() is None
    assert not env.publishers["youtube"].uploads

    _control(env).approve(video.id, True)
    posted = env.app().publish_due()
    assert posted is not None and posted.state == VideoState.POSTED.value


def test_publish_one_video_now(env: Env) -> None:
    video = _queued(env)
    app = env.app()
    app.killswitch.pause("manual", "test")
    with pytest.raises(ControlError, match="paused"):
        app.publish(video.id)
    app.resume()
    assert app.publish(video.id) == {"youtube": "posted"}
    with pytest.raises(ControlError):
        app.publish(video.id)
    assert len(env.publishers["youtube"].uploads) == 1


def test_slots_must_be_free_and_in_the_future(env: Env) -> None:
    first, second = env.app().produce(count=2)
    control = _control(env)
    slot = utcnow() + timedelta(days=3)
    control.set_slot(first.id, slot)
    assert env.repo.get_video(first.id).slot_at == slot
    with pytest.raises(ControlError):
        control.set_slot(second.id, slot)
    with pytest.raises(ControlError):
        control.set_slot(second.id, utcnow() - timedelta(hours=1))


# ------------------------------------------------------------------ settings


@pytest.fixture
def config_file(tmp_path: Path) -> Path:
    path = tmp_path / "config.yaml"
    path.write_bytes((ROOT / "config.yaml").read_bytes())
    return path


def test_every_setting_can_be_saved_without_losing_comments(config_file: Path) -> None:
    before = config_file.read_text(encoding="utf-8")
    values = {s["path"]: s["value"] for s in read_settings(AppConfig.model_validate(yaml.safe_load(before)))}
    assert set(values) == {s.path for s in SETTINGS}
    changes = {
        **values,
        "review_scripts": True,
        "platforms.instagram.enabled": True,
        "slots": ["07:15", "18:00"],
        "voice.voices": ["am_puck"],
        "quality.gate_min_avg": 6.5,
        "quality.banned_words": ["it's fine"[:2], "C# only"],
        "ideas.blocklist_domains": ["spam.com"],
    }
    config = save_settings(config_file, changes)

    assert config.review_scripts and config.platforms.instagram.enabled
    assert config.platforms.instagram.share_to_feed is True
    assert (config.slots, config.voice.voices) == (["07:15", "18:00"], ["am_puck"])
    assert config.quality.banned_words == ["it", "C# only"]
    after = config_file.read_text(encoding="utf-8")
    for line in before.splitlines():
        if "#" in line:
            assert line[line.index("#") :] in after
    save_settings(config_file, {"quality.banned_words": ["x"]})
    assert b"\r\r\n" not in config_file.read_bytes()


@pytest.mark.parametrize(
    "changes",
    [
        {"gemini.text_model": "x"},
        {"dry_run": False},
        {"posts_per_day": 9},
        {"posts_per_day": True},
        {"slots": ["25:99"]},
        {"slots": []},
        {"formats": ["nope"]},
        {"quality.banned_words": ['a"\ndry_run: false']},
        {"quality.min_duration_s": 60, "quality.max_duration_s": 30},
        {"quality.gate_min_single": 9, "quality.gate_min_avg": 7},
        {"require_approval": "yes"},
    ],
)
def test_bad_settings_leave_the_file_alone(config_file: Path, changes: dict[str, Any]) -> None:
    before = config_file.read_bytes()
    with pytest.raises(ConfigError):
        save_settings(config_file, changes)
    assert config_file.read_bytes() == before
    assert [p.name for p in config_file.parent.iterdir() if p.suffix == ".tmp"] == []


# ---------------------------------------------------------------------- HTTP


class RecordingRunner(JobRunner):
    def __init__(self, root: Path) -> None:
        super().__init__(root)
        self.started: list[list[str]] = []

    def start(self, command: str, options: dict[str, Any] | None = None) -> dict[str, Any]:
        self.started.append(self._build_args(command, options or {}))
        return {"ok": True}


@contextmanager
def _client(env: Env, runner: JobRunner) -> Iterator[httpx.Client]:
    server = create_server(DashboardData(env.services().settings, env.repo), port=0, jobs=runner)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with httpx.Client(base_url=f"http://127.0.0.1:{server.server_port}", timeout=5.0) as client:
            yield client
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_routes_steer_videos_and_ideas(env: Env) -> None:
    video = _queued(env)
    runner = RecordingRunner(env.tmp)
    with _client(env, runner) as client:

        def post(route: str, **body: Any) -> int:
            return client.post(route, json=body).status_code

        vid = video.id
        assert client.get("/controls.js").status_code == 200
        assert post("/api/video/approve", video_id=vid, approved=True) == 200
        assert client.get("/api/videos").json()["videos"][0]["approved"] is True
        assert client.get(f"/api/videos/{vid}").json()["control"]["queued"] is True
        slot = (utcnow() + timedelta(days=2)).isoformat(timespec="seconds")
        assert post("/api/video/slot", video_id=vid, slot_at=slot) == 400
        assert post("/api/video/slot", video_id=vid, slot_at=slot + "Z") == 200
        assert post("/api/video/publish", video_id=vid) == 200
        script = {"caption": "Better caption."}
        assert post("/api/video/script", video_id=vid, script=script, rebuild=True) == 200
        assert post("/api/video/rebuild", video_id=vid, step="render") == 200
        assert post("/api/video/rebuild", video_id=vid, step="nope") == 409
        assert post("/api/video/queue", video_id=vid) == 409
        assert post("/api/video/discard", video_id=vid) == 200
        assert post("/api/video/discard", video_id="1") == 400
        idea = client.post("/api/ideas/add", json={"url": "https://mine.com"}).json()["idea_id"]
        assert post("/api/ideas/status", idea_id=idea, status="skipped") == 200
        chosen = {"idea_ids": [idea], "format": "tool_spotlight", "voice": "af_heart"}
        assert post("/api/ideas/make", **chosen) == 200
        assert post("/api/ideas/make", **{**chosen, "voice": "--help"}) == 409
        assert post("/api/run/stop-after", on=True) == 409
    assert runner.started == [
        ["publish", str(vid)],
        ["retry", str(vid)],
        ["make", str(idea), "--format", "tool_spotlight", "--voice", "af_heart"],
    ]


def test_dry_run_blocks_post_now(env: Env) -> None:
    video = _queued(env)
    env.config = base_config(dry_run=True)
    runner = RecordingRunner(env.tmp)
    with _client(env, runner) as client:
        reply = client.post("/api/video/publish", json={"video_id": video.id})
    assert reply.status_code == 409 and "Dry Run" in reply.json()["error"]
    assert runner.started == []


def test_settings_and_stop_routes(env: Env, config_file: Path) -> None:
    progress = Progress(env.repo)
    with _client(env, RecordingRunner(env.tmp)) as client:
        assert client.post("/api/settings", json={"changes": {"require_approval": True}}).status_code == 200
        shown = {s["path"]: s["value"] for s in client.get("/api/settings").json()["settings"]}
        assert shown["require_approval"] is True
        assert client.post("/api/settings", json={"changes": {"posts_per_day": 7}}).status_code == 400
        assert client.post("/api/settings", json={}).status_code == 400
        progress.start_run("Producing videos")
        try:
            assert client.post("/api/run/stop-after", json={"on": True}).status_code == 200
            assert client.get("/api/jobs").json()["progress"]["stopping"] is True
        finally:
            progress.finish_run()


def test_other_websites_cannot_use_the_dashboard(env: Env) -> None:
    with _client(env, RecordingRunner(env.tmp)) as client:
        own = f"http://{client.base_url.netloc.decode()}"
        url = "/api/actions/pause"
        assert client.post(url, json={}, headers={"Origin": "https://evil.example"}).status_code == 403
        assert client.post(url, json={}, headers={"Origin": "null"}).status_code == 403
        assert client.get("/api/overview", headers={"Host": "evil.example"}).status_code == 403
        assert client.post(url, json={}, headers={"Origin": own}).status_code == 200
