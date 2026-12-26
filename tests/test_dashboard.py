"""Tests for the local admin dashboard data layer and HTTP server."""

from __future__ import annotations

import json
import threading
from typing import Any

import httpx

from reels_bot.dashboard import DashboardData, create_server
from reels_bot.db.models import VideoState
from tests.conftest import Env


def _seed(env: Env) -> tuple[DashboardData, int, int]:
    services = env.services()
    idea = env.repo.add_idea(
        name="CursorFlow",
        url="https://cursorflow.ai",
        domain="cursorflow.ai",
        description="Fast AI workflow runner",
        source="hackernews",
        source_score=120,
        category="dev",
        ai_score=8.5,
        suggested_format="tool_spotlight",
        status="selected",
    )
    video = env.repo.create_video(idea.id, "tool_spotlight")
    env.repo.transition(video.id, VideoState.SCRIPTED, "script written", voice="af_heart")
    env.repo.transition(video.id, VideoState.FAILED, "boom", attempts=2, last_error="CSP blocked inline style")
    env.repo.add_gate_score(
        video_id=video.id,
        attempt=1,
        hook=8.0,
        clarity=7.5,
        usefulness=8.5,
        visual=6.0,
        reasons_json=json.dumps({"visual": "Slightly cramped layout"}),
        passed=True,
    )
    work_dir = services.settings.paths.work_dir(video.id)
    work_dir.mkdir(parents=True, exist_ok=True)
    mp4 = work_dir / "final.mp4"
    mp4.write_bytes(b"0123456789abcdef")
    asset = env.repo.add_asset(video.id, "render", mp4, duration_s=28.4)
    env.repo.usage_incr("gemini")
    (services.settings.paths.logs / "2026-12-23.jsonl").write_text(
        json.dumps({"ts": "2026-12-23T06:00:00+00:00", "level": "INFO", "msg": "external_call", "service": "gemini"})
        + "\n",
        encoding="utf-8",
    )
    return DashboardData(services.settings, env.repo), video.id, asset.id


def test_dashboard_data_and_actions(env: Env) -> None:
    data, vid, aid = _seed(env)

    ov = data.overview()
    assert ov["kpis"]["total_videos"] == 1
    assert ov["kpis"]["failed"] == 1
    assert ov["kpis"]["avg_gate_score"] == 7.5
    assert ov["system"]["gemini"]["calls_today"] == 1

    videos = data.list_videos(state="failed", query="cursor")
    assert len(videos) == 1
    assert videos[0]["has_render"] is True
    assert videos[0]["latest_gate"]["avg"] == 7.5

    detail = data.video_detail(vid)
    assert detail is not None
    assert detail["idea"]["name"] == "CursorFlow"
    assert len(detail["gate_scores"]) == 1
    assert detail["assets"][0]["media_url"] == f"/media/{vid}/{aid}"

    # Pause -> Resume
    assert data.pause_publishing("manual", "checking quality")["ok"] is True
    assert data.overview()["system"]["paused"] is True
    assert data.resume_publishing()["lifted"] is True
    assert data.overview()["system"]["paused"] is False

    # A failed video explains itself and can be retried; an unknown one cannot
    assert videos[0]["diagnosis"]["action"] == "retry"
    assert detail["diagnosis"]["reason"] == "CSP blocked inline style"
    assert data.retry_problem([vid]) is None
    assert "not found" in (data.retry_problem([999]) or "")

    # Path traversal safety: asset outside work/ must not be served
    outside = env.tmp / "secret.txt"
    outside.write_text("secret", encoding="utf-8")
    bad_asset = env.repo.add_asset(vid, "render", outside)
    assert data.safe_media_path(vid, bad_asset.id) is None
    assert data.safe_media_path(vid, aid) == (env.tmp / "work" / str(vid) / "final.mp4").resolve()


def test_dashboard_http_server_and_range_streaming(env: Env) -> None:
    data, vid, aid = _seed(env)
    server = create_server(data, host="127.0.0.1", port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"

    try:
        with httpx.Client(base_url=base, timeout=5.0) as client:
            r_html = client.get("/")
            assert r_html.status_code == 200
            assert "reels-bot" in r_html.text

            r_ov = client.get("/api/overview")
            assert r_ov.status_code == 200
            assert r_ov.json()["kpis"]["total_videos"] == 1

            r_vids = client.get("/api/videos")
            assert r_vids.status_code == 200
            assert len(r_vids.json()["videos"]) == 1

            r_det = client.get(f"/api/videos/{vid}")
            assert r_det.status_code == 200
            assert r_det.json()["id"] == vid

            r_logs = client.get("/api/logs?level=INFO")
            assert r_logs.status_code == 200
            assert len(r_logs.json()["entries"]) == 1

            # HTTP Range streaming for video scrubbing
            r_range = client.get(f"/media/{vid}/{aid}", headers={"Range": "bytes=0-3"})
            assert r_range.status_code == 206
            assert r_range.content == b"0123"
            assert r_range.headers["content-range"] == "bytes 0-3/16"

            # Actions
            r_pause: Any = client.post("/api/actions/pause", json={"kind": "manual", "reason": "test"})
            assert r_pause.status_code == 200
            assert r_pause.json()["ok"] is True

            r_resume = client.post("/api/actions/resume", json={})
            assert r_resume.status_code == 200
            assert r_resume.json()["lifted"] is True

            # Shutdown is disabled when on_shutdown is not configured
            r_sd = client.post("/api/actions/shutdown", json={})
            assert r_sd.status_code == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_desktop_shutdown_and_port_selection(env: Env) -> None:
    from reels_bot.desktop import _pick_port

    data, _, _ = _seed(env)
    port = _pick_port("127.0.0.1", 0)
    assert port > 0

    called = threading.Event()
    server = create_server(data, host="127.0.0.1", port=0, on_shutdown=called.set)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with httpx.Client(base_url=base, timeout=5.0) as client:
            ov = client.get("/api/overview").json()
            assert ov["system"]["desktop_mode"] is True

            res = client.post("/api/actions/shutdown", json={})
            assert res.status_code == 200
            assert res.json()["ok"] is True
            assert called.wait(timeout=2.0)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)


def test_dry_run_toggle_and_job_runner_allowlist(env: Env) -> None:
    from reels_bot.dashboard import JobRunner

    data, _, _ = _seed(env)
    cfg_path = env.tmp / "config.yaml"
    cfg_path.write_text(
        "# top comment\ndry_run: true  # keep safe\n"
        "timezone_local: Asia/Colombo\naudience_timezone: America/New_York\n"
        "posts_per_day: 1\nslots: ['08:30']\nproduce_at: '01:00'\nformats: [tool_spotlight]\n"
        "gemini:\n  text_model: t\n  judge_model: j\n  embed_model: e\n"
        "voice:\n  voices: [af_heart]\n"
        "ideas:\n  sources: [hackernews]\n",
        encoding="utf-8",
    )

    res = data.set_dry_run(False)
    assert res["ok"] is True
    assert data.settings.config.dry_run is False
    updated_text = cfg_path.read_text(encoding="utf-8")
    assert "# top comment" in updated_text
    assert "dry_run: false  # keep safe" in updated_text

    runner = JobRunner(env.tmp)
    server = create_server(data, host="127.0.0.1", port=0, jobs=runner)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        with httpx.Client(base_url=base, timeout=5.0) as client:
            assert client.get("/api/jobs").status_code == 200
            assert client.get("/api/scheduler").status_code == 200

            # Disallowed command must be rejected with 400
            bad = client.post("/api/actions/run-job", json={"command": "rm -rf /"})
            assert bad.status_code == 400
            assert bad.json()["ok"] is False

            # Toggle dry_run via HTTP
            toggled = client.post("/api/actions/set-dry-run", json={"dry_run": True})
            assert toggled.status_code == 200
            assert toggled.json()["dry_run"] is True
    finally:
        runner.stop_all()
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
