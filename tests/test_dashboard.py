"""Local admin dashboard: read views, owner actions, and the localhost-only guards."""

from __future__ import annotations

from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from reels_bot.dashboard.server import TOKEN_HEADER, create_app
from reels_bot.db.models import VideoState
from tests.conftest import Env
from tests.fakes import FakeSource, candidates

TOKEN = "test-token"
BASE = "http://127.0.0.1"


def _client(env: Env, **overrides: Any) -> tuple[TestClient, Any]:
    bot = env.app(**overrides)
    return TestClient(create_app(bot, TOKEN), base_url=BASE), bot


def _queued_video(env: Env) -> tuple[TestClient, Any, int]:
    env.sources = [FakeSource("hackernews", candidates(1))]
    client, bot = _client(env)
    video = bot.produce(count=1)[-1]
    assert video.state == VideoState.QUEUED.value
    return client, bot, video.id


def _post(client: TestClient, path: str, token: str | None = TOKEN) -> Any:
    return client.post(path, headers={TOKEN_HEADER: token} if token else {})


def test_page_carries_the_token_and_loads_nothing_from_the_internet(env: Env) -> None:
    client, _ = _client(env)
    page = client.get("/")
    assert page.status_code == 200 and TOKEN in page.text
    assert "http://" not in page.text and "https://" not in page.text  # works offline, leaks nothing


def test_overview_shows_mode_pause_usage_and_counts(env: Env) -> None:
    client, _bot, _vid = _queued_video(env)
    data = client.get("/api/overview").json()
    assert data["dry_run"] is False and data["paused"] is False
    assert data["counts"]["queued"] == 1
    assert any(u["service"] == "gemini" for u in data["usage"])


def test_video_list_has_title_scores_tools_and_playable_file(env: Env) -> None:
    client, _bot, vid = _queued_video(env)
    row = next(v for v in client.get("/api/videos").json() if v["id"] == vid)
    assert row["title"] and row["state"] == "queued" and row["has_video"] is True
    assert row["scores"]["hook"] == 8 and row["scores"]["average"] == 8
    assert row["tools"] and row["hashtags"][0].startswith("#")
    assert row["can_publish"] is True and row["posts"] == []


def test_publish_uploads_once_and_marks_the_video_posted(env: Env) -> None:
    client, _bot, vid = _queued_video(env)
    response = _post(client, f"/api/videos/{vid}/publish")
    assert response.status_code == 200, response.text
    assert response.json()["results"] == {"youtube": "posted"}
    assert len(env.publishers["youtube"].uploads) == 1
    row = next(v for v in client.get("/api/videos").json() if v["id"] == vid)
    assert row["state"] == "posted" and row["posts"][0]["url"].startswith("https://youtube.example/")
    assert _post(client, f"/api/videos/{vid}/publish").status_code == 409  # never twice
    assert len(env.publishers["youtube"].uploads) == 1


def test_reject_stops_a_video_and_cannot_touch_a_posted_one(env: Env) -> None:
    client, bot, vid = _queued_video(env)
    assert _post(client, f"/api/videos/{vid}/reject").status_code == 200
    video = bot.repo.get_video(vid)
    assert video.state == VideoState.REJECTED.value and "owner" in (video.reject_reason or "")
    bot.repo.transition(vid, VideoState.POSTED)
    assert _post(client, f"/api/videos/{vid}/reject").status_code == 409


def test_actions_need_the_session_token(env: Env) -> None:
    client, _bot, vid = _queued_video(env)
    assert _post(client, f"/api/videos/{vid}/publish", token=None).status_code == 403
    assert _post(client, f"/api/videos/{vid}/publish", token="wrong").status_code == 403
    assert env.publishers["youtube"].uploads == []


def test_other_host_names_are_refused(env: Env) -> None:
    bot = env.app()
    evil = TestClient(create_app(bot, TOKEN), base_url="http://attacker.example")
    assert evil.get("/api/overview").status_code == 400  # blocks DNS-rebinding pages


def test_media_streams_the_render_with_range_support(env: Env) -> None:
    client, _bot, vid = _queued_video(env)
    full = client.get(f"/media/{vid}")
    assert full.status_code == 200 and full.content == b"final-mp4"
    part = client.get(f"/media/{vid}", headers={"Range": "bytes=0-4"})
    assert part.status_code == 206 and part.content == b"final"
    assert client.get("/media/9999").status_code == 404


def test_resume_lifts_a_pause(env: Env) -> None:
    client, bot = _client(env)
    bot.killswitch.pause("policy", "test pause")
    assert client.get("/api/overview").json()["paused"] is True
    assert _post(client, "/api/resume").status_code == 200
    assert client.get("/api/overview").json()["paused"] is False


def test_unknown_video_is_404(env: Env) -> None:
    client, _ = _client(env)
    assert _post(client, "/api/videos/9999/publish").status_code == 404
