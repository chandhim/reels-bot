"""Automated acceptance tests AT-1..AT-6 and AT-10..AT-15 (SRS section 10)."""

from __future__ import annotations

import itertools
import json
import re
from datetime import timedelta
from pathlib import Path

import httpx
import pytest

from reels_bot.db.models import PIPELINE_ORDER, VideoState
from reels_bot.http import HttpClient
from reels_bot.interfaces import PublishError, PublishRequest
from reels_bot.ops.tokens import TokenStore
from reels_bot.publish.instagram import InstagramClient
from reels_bot.publish.meta import SupabaseStorage
from reels_bot.publishing import PublishService
from reels_bot.qa import checks
from reels_bot.render.timeline import Layer, Shot, Timeline
from reels_bot.stats import learn
from tests.conftest import ROOT, Env, base_config
from tests.fakes import FakePublisher, FakeSource, candidates, make_script

# ------------------------------------------------------------------ AT-1


def test_at1_full_pipeline_with_fakes(env: Env) -> None:
    bot = env.app()
    videos = bot.produce(count=1)
    queued = [v for v in videos if v.state == VideoState.QUEUED.value]
    assert len(queued) == 1
    video = queued[0]
    final = env.tmp / "work" / str(video.id) / "final.mp4"
    assert final.exists(), "a render is produced"
    history = [h.to_state for h in env.repo.state_history(video.id)]
    expected = [s.value for s in PIPELINE_ORDER[: PIPELINE_ORDER.index(VideoState.QUEUED) + 1]]
    assert history == expected, "every state change is recorded"
    composition, props = env.renderer.renders[-1]
    assert composition == "ToolSpotlight"
    assert props["width"] == 1080 and props["height"] == 1920 and props["fps"] == 30
    assert props["music"] and props["captions"]
    # The scheduler later posts it once its slot passes.
    env.clock.now = video.slot_at + timedelta(minutes=1)
    posted = env.app().publish_due()
    assert posted is not None and posted.state == VideoState.POSTED.value
    upload = env.publishers["youtube"].uploads[0]
    assert upload.title.endswith("#Shorts")
    assert "Stock video: Jane Doe (Pexels)" in upload.description
    assert f"utm_content={video.id}" in upload.description  # FR-STAT-4


def test_dry_run_never_publishes(env: Env) -> None:
    env.config = base_config(dry_run=True)
    bot = env.app()
    video = next(v for v in bot.produce(count=1) if v.state == VideoState.QUEUED.value)
    env.clock.now = video.slot_at + timedelta(minutes=1)
    env.app().publish_due()
    assert env.publishers["youtube"].uploads == []
    assert env.repo.get_video(video.id).state == VideoState.QUEUED.value


# ------------------------------------------------------------------ AT-2


def test_at2_crash_just_after_upload_does_not_duplicate(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    bot = env.app()
    video = next(v for v in bot.produce(count=1) if v.state == VideoState.QUEUED.value)
    env.clock.now = video.slot_at + timedelta(minutes=1)

    original = PublishService._mark_posted
    crashed = {"done": False}

    def crash_once(self: PublishService, *args: object) -> None:
        if not crashed["done"]:
            crashed["done"] = True
            raise SystemExit("simulated crash just after upload")
        original(self, *args)  # type: ignore[arg-type]

    monkeypatch.setattr(PublishService, "_mark_posted", crash_once)
    with pytest.raises(SystemExit):
        env.app().publish_due()
    assert len(env.publishers["youtube"].uploads) == 1
    env.app().publish_due()  # the next scheduled run
    env.app().publish_due()
    assert len(env.publishers["youtube"].uploads) == 1, "no duplicate upload"
    posts = env.repo.posts_for_video(video.id)
    assert len(posts) == 1 and posts[0].status == "posted"
    assert env.repo.get_video(video.id).state == VideoState.POSTED.value


# ------------------------------------------------------------------ AT-3


def test_at3_script_schema_fails_three_times(env: Env) -> None:
    bad = {
        "title": "x" * 90,
        "hook": "too short",
        "points": [],
        "cta": "",
        "caption": "",
        "hashtags": [],
        "broll_queries": [],
        "format": "tool_spotlight",
    }
    env.llm.script_queue = [bad, bad, bad]
    env.sources = [FakeSource("hackernews", candidates(1))]
    video = env.app().produce(count=1)[-1]
    assert video.state == VideoState.REJECTED.value
    assert video.reject_reason and "failed validation 3 times" in video.reject_reason
    assert env.llm.calls["script"] == 3


# ------------------------------------------------------------------ AT-4


def test_at4_captcha_page_is_rejected_without_bypass(env: Env) -> None:
    env.sources = [FakeSource("hackernews", candidates(1, prefix="captcha"))]
    bot = env.app()
    ideas_before = env.repo.ideas_with_status("new")
    assert ideas_before == []
    bot.produce(count=1)
    idea = env.repo.ideas_with_status("skipped")[0]
    assert idea.skip_reason == "captcha or bot check"
    assert env.recorder.calls == [], "nothing was recorded and nothing was clicked"


def test_at4_captcha_at_script_time_rejects_video(env: Env) -> None:
    """The page turned into a bot check after the idea was selected."""
    bot = env.app()
    idea = env.repo.add_idea(
        name="Late",
        url="https://captcha-late.example.com/",
        domain="captcha-late.example.com",
        source="hackernews",
        source_score=1,
        status="selected",
    )
    video = env.repo.create_video(idea.id, "tool_spotlight")
    tools = [{"idea_id": idea.id, "name": "Late", "url": idea.url, "domain": idea.domain, "page_text": ""}]
    env.repo.update_video(video.id, tools_json=json.dumps(tools))
    result = bot.producer.advance(video.id)
    assert result.state == VideoState.REJECTED.value
    assert "captcha" in (result.reject_reason or "")


# ------------------------------------------------------------------ AT-5


def test_at5_recording_under_half_of_runtime_is_rejected() -> None:
    timeline = Timeline(
        40.0,
        [
            Shot("broll", 0, 22, [Layer("b.mp4", 0)]),
            Shot("recording", 22, 40, [Layer("r.mp4", 0)]),
        ],
    )
    assert timeline.recording_share() < 0.5
    problems = checks.content_problems("caption", False, "text", [], timeline.recording_share(), 0.5)
    assert any("screen recording fills" in p for p in problems)


def test_at5_through_pipeline(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Timeline, "recording_share", lambda self: 0.3)
    video = env.app().produce(count=1)[0]
    assert video.state == VideoState.REJECTED.value
    assert "screen recording fills 30%" in (video.reject_reason or "")


# ------------------------------------------------------------------ AT-6

PAID_PATTERNS = [
    re.compile(r"gemini-[\w.\-]*(pro|ultra)\b", re.I),
    re.compile(r"\b(gpt-[\w.]+|dall-e|o1-|claude-[\w.]+|text-embedding-3|imagen-|veo-)", re.I),
    re.compile(r"elevenlabs|openai|anthropic", re.I),
    re.compile(r"billing_?account|enable_?billing|setup_?billing|paid_?tier|tier\s*[:=]\s*[\"']?paid", re.I),
]


def test_at6_cost_guard_scan() -> None:
    files = [
        ROOT / "config.yaml",
        ROOT / "pyproject.toml",
        *(ROOT / "src").rglob("*.py"),
        *(ROOT / "src").rglob("*.txt"),
        *(ROOT / "remotion" / "src").rglob("*.ts*"),
    ]
    hits = []
    for path in files:
        text = path.read_text(encoding="utf-8")
        for pattern in PAID_PATTERNS:
            for match in pattern.finditer(text):
                hits.append(f"{path.relative_to(ROOT)}: {match.group(0)}")
    assert hits == [], f"paid model names or billing settings found: {hits}"


# ------------------------------------------------------------------ AT-10


def test_at10_instagram_resumable_fails_uses_supabase_and_deletes(tmp_path: Path) -> None:
    calls: list[tuple[str, str]] = []
    statuses = iter(["IN_PROGRESS", "FINISHED"])

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        calls.append((request.method, url))
        if "content_publishing_limit" in url:
            return httpx.Response(200, json={"data": [{"quota_usage": 3, "config": {"quota_total": 100}}]})
        if url.endswith("/media") and request.method == "POST":
            body = request.content.decode()
            if "upload_type=resumable" in body:
                return httpx.Response(
                    200, json={"id": "c1", "uri": "https://rupload.facebook.com/ig-api-upload/v27.0/c1"}
                )
            assert "video_url=" in body and "is_ai_generated=true" in body
            return httpx.Response(200, json={"id": "c2"})
        if "rupload.facebook.com" in url:
            return httpx.Response(400, json={"debug_info": {"retriable": False, "type": "ProcessingFailedError"}})
        if "/storage/v1/object/reels/" in url and request.method == "POST":
            return httpx.Response(200, json={"Key": "reels/x.mp4"})
        if "/storage/v1/object/reels" in url and request.method == "DELETE":
            return httpx.Response(200, json=[])
        if url.split("?")[0].endswith("/c2"):
            return httpx.Response(200, json={"status_code": next(statuses)})
        if "media_publish" in url:
            return httpx.Response(200, json={"id": "m1"})
        if url.split("?")[0].endswith("/m1"):
            return httpx.Response(200, json={"permalink": "https://instagram.com/reel/m1"})
        return httpx.Response(404, json={"error": {"message": f"unexpected {url}"}})

    http = HttpClient(transport=httpx.MockTransport(handler), sleep=lambda _s: None)
    store = TokenStore(tmp_path / "tokens")
    store.save("instagram", {"access_token": "IGQtest", "user_id": "17841"})
    supabase = SupabaseStorage(http, "https://proj.supabase.co", "service-key")
    client = InstagramClient(http, store, True, supabase, sleep=lambda _s: None)
    video = tmp_path / "final.mp4"
    video.write_bytes(b"0" * 1024)
    result = client.publish(PublishRequest(7, video, "Title", "Caption utm_content=7", ["ai"], True, ""))
    assert result.remote_id == "m1" and result.extra["fallback"] is True
    methods = [(m, u) for m, u in calls if "supabase" in u]
    assert methods[0][0] == "POST" and methods[-1][0] == "DELETE", "fallback file uploaded, then deleted"


# ------------------------------------------------------------------ AT-11


def low_scores() -> dict[str, object]:
    return {
        "hook": 3,
        "clarity": 6,
        "usefulness": 5,
        "visual": 7,
        "reasons": {"hook": "slow start", "clarity": "ok", "usefulness": "thin", "visual": "fine"},
    }


def test_at11_weak_script_rewritten_once_then_rejected(env: Env) -> None:
    env.llm.judge_queue = [low_scores(), low_scores()]
    env.sources = [FakeSource("hackernews", candidates(1))]
    video = env.app().produce(count=1)[-1]
    assert video.state == VideoState.REJECTED.value
    assert "score gate failed twice" in (video.reject_reason or "")
    scores = env.repo.gate_scores(video.id)
    assert [s.passed for s in scores] == [False, False]
    assert env.llm.calls["script"] == 2, "rewritten exactly once"
    rewrite_prompt = [p for p in env.llm.prompts if p.startswith("You write scripts")][-1]
    assert "slow start" in rewrite_prompt, "judge reasons are added to the prompt"
    history = [h.to_state for h in env.repo.state_history(video.id)]
    assert history.count(VideoState.SCRIPTED.value) == 2, "sent back to scripted once"


def test_gate_pass_after_rewrite(env: Env) -> None:
    env.llm.judge_queue = [low_scores()]
    video = env.app().produce(count=1)[0]
    assert video.state == VideoState.QUEUED.value
    assert [s.passed for s in env.repo.gate_scores(video.id)] == [False, True]


# ------------------------------------------------------------------ AT-12


def test_at12_near_copy_of_past_script_is_rejected(env: Env) -> None:
    fixed = make_script("tool_spotlight", 1)
    env.llm.script_queue = [fixed]
    first = env.app().produce(count=1)[0]
    env.repo.transition(first.id, VideoState.POSTED, posted_at=env.clock.now)
    copy = dict(fixed, title="This AI tool writes your emails!")
    env.llm.script_queue = [copy]
    second = env.app().produce(count=1)[-1]
    assert second.state == VideoState.REJECTED.value
    assert "near-copy" in (second.reject_reason or "")


# ------------------------------------------------------------------ AT-13


def test_at13_policy_rejection_pauses_until_resume(env: Env) -> None:
    yt = env.publishers["youtube"]
    yt.errors = [PublishError("video violates policy", kind="policy", status_code=403)]
    bot = env.app()
    bot.produce(count=2)
    queued = sorted(env.repo.videos_in([VideoState.QUEUED]), key=lambda v: v.slot_at)
    env.clock.now = queued[0].slot_at + timedelta(minutes=1)
    env.app().publish_due()
    assert env.app().killswitch.is_paused()
    assert any("paused publishing" in m for m in env.alerter.messages), "an alert is sent"
    env.clock.now += timedelta(days=2)
    env.app().publish_due()
    assert yt.uploads == [], "stays paused (policy pauses never lift by themselves)"
    assert env.app().resume() is True
    env.app().publish_due()
    assert len(yt.uploads) == 1


def test_temporary_pause_lifts_after_24h(env: Env) -> None:
    ks = env.app().killswitch
    ks.pause("failures", "3 publishes in a row failed", now=env.clock.now)
    assert ks.is_paused(env.clock.now + timedelta(hours=23))
    assert not ks.is_paused(env.clock.now + timedelta(hours=25))


def test_upload_status_rejected_triggers_kill_switch(env: Env) -> None:
    from reels_bot.interfaces import RemoteStatus

    env.publishers["youtube"].remote_status = RemoteStatus("rejected", "duplicate")
    video = env.app().produce(count=1)[0]
    env.clock.now = video.slot_at + timedelta(minutes=1)
    env.app().publish_due()
    state = env.app().killswitch.state()
    assert state.paused and state.kind == "policy"


# ------------------------------------------------------------------ AT-14


def test_at14_stats_for_20_posts_feed_the_prompt(env: Env) -> None:
    base = env.clock.now - timedelta(days=5)
    for i in range(20):
        idea = env.repo.add_idea(
            name=f"T{i}",
            url=f"https://t{i}.example",
            domain=f"t{i}.example",
            source="hn",
            source_score=1,
            status="selected",
            category="coding" if i >= 15 else "writing",
        )
        video = env.repo.create_video(idea.id, "tool_spotlight")
        script = make_script("tool_spotlight", 1, title=f"Title number {i}", hook=f"Unique hook number {i} here")
        env.repo.update_video(video.id, script_json=json.dumps(script))
        env.repo.transition(video.id, VideoState.POSTED, posted_at=base)
        post = env.repo.upsert_post(video.id, "youtube", status="posted", remote_id=f"yt{i}", posted_at=base)
        env.repo.add_stat(post_id=post.id, checkpoint="48h", views=100 + i * 50)
    learn.update_performance(env.repo)
    perf = [p.performance for p in env.repo.recent_posts(20)]
    assert all(p is not None for p in perf)
    examples = learn.best_examples(env.repo)
    assert "Unique hook number 19 here" in examples[0]
    bonus = learn.category_bonus(env.repo)
    assert bonus.get("coding", 0) > 0 and "writing" not in bonus
    env.app().produce(count=1)
    script_prompt = next(p for p in env.llm.prompts if p.startswith("You write scripts"))
    assert "Unique hook number 19 here" in script_prompt


# ------------------------------------------------------------------ AT-15


def test_at15_formats_never_repeat_back_to_back(env: Env) -> None:
    env.config = base_config(formats=["tool_spotlight", "hidden_feature", "three_tools", "tool_vs_tool"])
    env.sources = [FakeSource("hackernews", candidates(60))]
    bot = env.app()
    made = []
    for _ in range(10):
        made += [v for v in bot.produce(count=1) if v.state == VideoState.QUEUED.value]
    assert len(made) == 10
    formats = [v.format for v in sorted(made, key=lambda v: v.id)]
    assert all(a != b for a, b in itertools.pairwise(formats)), formats
    assert len(set(formats)) == 4, "all four formats rotate"
    compositions = {c for c, _ in env.renderer.renders}
    assert compositions == {"ToolSpotlight", "HiddenFeature", "ThreeTools", "ToolVsTool"}


def test_multiple_platforms_publish_same_video(env: Env) -> None:
    """Automated stand-in for AT-9: one video goes to all three platforms in one run."""
    env.config = base_config(
        platforms={
            "youtube": {"enabled": True},
            "instagram": {"enabled": True},
            "facebook": {"enabled": True, "page_id": "123"},
        }
    )
    env.publishers = {p: FakePublisher(p) for p in ("youtube", "instagram", "facebook")}
    video = env.app().produce(count=1)[0]
    env.clock.now = video.slot_at + timedelta(minutes=1)
    result = env.app().publish_due()
    assert result is not None and result.state == VideoState.POSTED.value
    assert {p.platform for p in env.repo.posts_for_video(video.id)} == {"youtube", "instagram", "facebook"}
    assert not env.publishers["instagram"].uploads[0].title.endswith("#Shorts")


def test_the_judge_sees_enough_frames_and_the_filmed_actions(env: Env) -> None:
    env.app().produce(count=1)
    assert env.llm.judged_frames == [24]
    prompt = next(p for p in env.llm.prompts if p.startswith("You are a strict reviewer"))
    assert "the cursor clicks a control on the page" in prompt
