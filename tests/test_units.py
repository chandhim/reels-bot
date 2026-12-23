"""Unit tests per module (TDD companions to the acceptance tests)."""

from __future__ import annotations

import json
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

from reels_bot.broll.pexels import pick_clips
from reels_bot.broll.pixabay import PixabayClient
from reels_bot.broll.stock import MultiStock, NoStockSource
from reels_bot.config import ConfigError, load_app_config, load_settings
from reels_bot.db.models import VideoState
from reels_bot.formats import choose_format
from reels_bot.http import HttpClient, HttpError
from reels_bot.ideas.score import IdeaService, affiliate_for
from reels_bot.ideas.sources import GitHubSource, HackerNewsSource, ProductHuntSource, clean_show_hn_title, domain_of
from reels_bot.interfaces import PageSnapshot, PointTiming, PublishError, StockClip
from reels_bot.ops.killswitch import KillSwitch
from reels_bot.ops.log import prune_logs, scrub
from reels_bot.ops.meta_auth import code_from_redirect, refresh_meta_tokens
from reels_bot.ops.scheduler import LockBusy, effective_posts_per_day, file_lock, next_free_slot, slot_times_for_day
from reels_bot.ops.tokens import TokenStore
from reels_bot.publish.common import build_caption, with_utm, youtube_title
from reels_bot.publish.meta import classify_meta_error
from reels_bot.publish.youtube import classify_google_error
from reels_bot.qa import checks
from reels_bot.qa.duplicates import cosine, is_duplicate, pack, unpack
from reels_bot.qa.gate import decide
from reels_bot.record.detect import blocked_reason
from reels_bot.render.remotion import pick_music
from reels_bot.render.timeline import RecordingInfo, build_timeline
from reels_bot.script.writer import Script, ScriptRejected, ScriptWriter, ToolPage, validate_script, word_count
from reels_bot.voice.tts import SegmentTiming, pick_voice
from tests.conftest import ROOT, Env
from tests.fakes import FakeAlerter, FakeLLM, FakeSource, FakeStock, candidates, html_to_text, make_script, page_html

# ------------------------------------------------------------------ config (FR-CFG-1..3)


def test_config_loads_shipped_file() -> None:
    cfg = load_app_config(ROOT / "config.yaml")
    assert cfg.platforms.enabled_names() == ["youtube"]
    assert cfg.dry_run is True


def test_config_error_names_bad_keys(tmp_path: Path) -> None:
    raw = (ROOT / "config.yaml").read_text(encoding="utf-8").replace('slots: ["08:30", "19:30"]', 'slots: ["8:3"]')
    raw = raw.replace('text_model: "gemini-3.5-flash-lite"', "text_model: ''")
    (tmp_path / "config.yaml").write_text(raw, encoding="utf-8")
    with pytest.raises(ConfigError) as err:
        load_settings(tmp_path)
    assert "slots" in str(err.value) and "gemini.text_model" in str(err.value)


def test_config_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="not found"):
        load_settings(tmp_path)


def test_secrets_from_env_file(tmp_path: Path) -> None:
    (tmp_path / "config.yaml").write_text((ROOT / "config.yaml").read_text(encoding="utf-8"), encoding="utf-8")
    (tmp_path / ".env").write_text("PEXELS_API_KEY=abc123\n", encoding="utf-8")
    assert load_settings(tmp_path).secrets.pexels_api_key == "abc123"


# ------------------------------------------------------------------ logging (FR-LOG, NFR-6)


def test_scrub_removes_tokens() -> None:
    line = 'key=AIzaSyA1234567890abcdefghijklmnop token: "ya29.a0Abc_def-123" Bearer abcdefghijklmnop ghp_' + "x" * 30
    out = scrub(line)
    assert "AIza" not in out and "ya29" not in out and "abcdefghijklmnop" not in out and "ghp_" not in out


def test_logs_kept_14_days(tmp_path: Path) -> None:
    for day in ("2026-11-01", "2026-12-01", "2026-12-12"):
        (tmp_path / f"{day}.jsonl").write_text("{}", encoding="utf-8")
    removed = prune_logs(tmp_path, 14, today=datetime(2026, 12, 13, tzinfo=UTC))
    assert removed == 1 and not (tmp_path / "2026-11-01.jsonl").exists()


def test_external_calls_are_counted_and_logged(env: Env) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"hits": []})

    http = HttpClient(env.repo, transport=httpx.MockTransport(handler))
    HackerNewsSource(http).fetch()
    assert env.repo.usage_calls("hackernews") == 1
    log_files = list((env.tmp / "logs").glob("*.jsonl"))
    entries = [json.loads(line) for f in log_files for line in f.read_text(encoding="utf-8").splitlines()]
    call = next(e for e in entries if e["msg"] == "external_call")
    assert call["service"] == "hackernews" and call["status"] == 200 and "duration_ms" in call


# ------------------------------------------------------------------ http retries (section 6)


def test_http_retries_429_then_succeeds() -> None:
    responses = iter([httpx.Response(429), httpx.Response(503), httpx.Response(200, json={"ok": True})])
    http = HttpClient(transport=httpx.MockTransport(lambda r: next(responses)), sleep=lambda _s: None)
    assert http.get_json("svc", "x", "https://x.test") == {"ok": True}


def test_http_no_retry_on_4xx() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return httpx.Response(403, json={"error": {"message": "nope"}})

    http = HttpClient(transport=httpx.MockTransport(handler), sleep=lambda _s: None)
    with pytest.raises(HttpError) as err:
        http.get_json("svc", "x", "https://x.test")
    assert err.value.status_code == 403 and len(calls) == 1


def test_http_quota_guard(env: Env) -> None:
    from reels_bot.ops.log import QuotaExceeded

    http = HttpClient(env.repo, transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    http.get_json("pexels", "s", "https://x.test", daily_limit=1)
    with pytest.raises(QuotaExceeded):
        http.get_json("pexels", "s", "https://x.test", daily_limit=1)


# ------------------------------------------------------------------ ideas (FR-IDEA-1..4)


def test_sources_parse_responses() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "hn.algolia.com":
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {"title": "Show HN: Quill – An AI writing agent", "url": "https://quill.dev", "points": 120},
                        {"title": "Show HN: A chess clock", "url": "https://chess.example", "points": 50},
                    ]
                },
            )
        if host == "api.producthunt.com":
            assert request.headers["Authorization"] == "Bearer ph-token"
            return httpx.Response(
                200,
                json={
                    "data": {
                        "posts": {
                            "edges": [
                                {
                                    "node": {
                                        "name": "Lens",
                                        "tagline": "AI photo fixer",
                                        "website": "https://lens.ai",
                                        "votesCount": 300,
                                    }
                                }
                            ]
                        }
                    }
                },
            )
        return httpx.Response(
            200,
            json={
                "items": [
                    {
                        "name": "agentkit",
                        "homepage": "",
                        "html_url": "https://github.com/x/agentkit",
                        "description": "LLM agents",
                        "stargazers_count": 900,
                    }
                ]
            },
        )

    http = HttpClient(transport=httpx.MockTransport(handler))
    hn = HackerNewsSource(http).fetch()
    assert [c.name for c in hn] == ["Quill"]
    assert ProductHuntSource(http, "ph-token").fetch()[0].url == "https://lens.ai"
    assert GitHubSource(http).fetch()[0].url == "https://github.com/x/agentkit"


def test_show_hn_title_and_domain() -> None:
    assert clean_show_hn_title("Show HN: Foo - A tool for AI") == ("Foo", "A tool for AI")
    assert domain_of("https://www.Example.com/path") == "example.com"


def test_failing_source_does_not_stop_others(env: Env) -> None:
    svc = IdeaService(env.repo, env.config, env.llm, env.pages)
    found = svc.collect([FakeSource("producthunt", [], fail=True), FakeSource("hackernews", candidates(3))])
    assert len(found) == 3


def test_ideas_dedupe_and_filters(env: Env) -> None:
    cfg = env.config.model_copy(
        update={"ideas": env.config.ideas.model_copy(update={"blocklist_domains": ["tool1.example.com"]})}
    )
    env.llm.idea_overrides = {"Tool 2": {"category": "crypto", "blocked": True}}
    svc = IdeaService(env.repo, cfg, env.llm, env.pages)
    cands = candidates(4) + candidates(1)  # duplicate domain of tool0
    stored = svc.store(cands)
    assert len(stored) == 4
    ranked = svc.rank(stored)
    skipped = {i.domain: i.skip_reason for i in env.repo.ideas_with_status("skipped")}
    assert skipped["tool1.example.com"] == "domain on blocklist"
    assert "blocked category" in (skipped["tool2.example.com"] or "")
    assert {r.idea_id for r in ranked} == {stored[0].id, stored[3].id}


def test_domain_cooldown(env: Env) -> None:
    idea = env.repo.add_idea(
        name="Old",
        url="https://tool0.example.com/",
        domain="tool0.example.com",
        source="hn",
        source_score=1,
        status="selected",
    )
    env.repo.create_video(idea.id, "tool_spotlight")
    svc = IdeaService(env.repo, env.config, env.llm, env.pages)
    fresh = env.repo.add_idea(
        name="Tool 0", url="https://tool0.example.com/", domain="tool0.example.com", source="hn", source_score=1
    )
    assert svc.evaluate(fresh) is None
    assert "covered in the last 90 days" in (env.repo.get_idea(fresh.id).skip_reason or "")


def test_affiliate_bonus_and_lookup() -> None:
    assert (
        affiliate_for("app.mailmate.io", {"mailmate.io": "https://mailmate.io/?ref=x"}) == "https://mailmate.io/?ref=x"
    )
    assert affiliate_for("other.io", {"mailmate.io": "u"}) is None


# ------------------------------------------------------------------ page detection (FR-REC-4)


def snapshot(fixture: str, url: str = "https://x.test/") -> PageSnapshot:
    html = page_html(fixture)
    return PageSnapshot(url, url, 200, html_to_text(html), html)


def test_detect_pages() -> None:
    assert blocked_reason(snapshot("tool_page.html")) is None
    assert blocked_reason(snapshot("captcha_page.html")) == "captcha or bot check"
    assert blocked_reason(snapshot("login_page.html")) == "login required"
    assert blocked_reason(PageSnapshot("u", "u", 200, "Hi", "<html></html>")) == "page is mostly blank"
    assert blocked_reason(PageSnapshot("u", "https://x.test/login", 200, "a " * 100, "")) == "login required"


# ------------------------------------------------------------------ script (FR-SCR-1..5)


def tool_pages(n: int = 1) -> list[ToolPage]:
    text = html_to_text(page_html("tool_page.html"))
    return [ToolPage(i, f"T{i}", f"https://t{i}.test", f"t{i}.test", text) for i in range(n)]


def test_valid_script_passes_and_word_count_in_range() -> None:
    script = Script.model_validate(make_script("tool_spotlight", 1))
    assert validate_script(script, tool_pages(), ["revolutionary"], "tool_spotlight") == []
    assert 75 <= word_count(script.narration_text()) <= 110


def test_script_rules() -> None:
    data = make_script("tool_spotlight", 1)
    data["points"][0]["scroll_target"] = "Text that is not on the page"
    data["caption"] = "A revolutionary tool"
    problems = validate_script(Script.model_validate(data), tool_pages(), ["revolutionary"], "tool_spotlight")
    assert any("scroll_target" in p for p in problems) and any("banned" in p for p in problems)
    short = make_script("tool_spotlight", 1)
    for p in short["points"]:
        p["narration"] = "Short."
    assert any(
        "FR-SCR-3" in p for p in validate_script(Script.model_validate(short), tool_pages(), [], "tool_spotlight")
    )


def test_script_schema_limits() -> None:
    data = make_script("tool_spotlight", 1)
    data["hook"] = "one two three four five six seven eight nine ten eleven twelve thirteen"
    with pytest.raises(ValueError):
        Script.model_validate(data)


def test_writer_retries_then_rejects() -> None:
    llm = FakeLLM(script_queue=[{"bad": 1}, {"bad": 2}, {"bad": 3}])
    with pytest.raises(ScriptRejected):
        ScriptWriter(llm, "m", []).write(tool_pages(), "tool_spotlight")
    assert llm.calls["script"] == 3


def test_writer_prompt_forbids_unsourced_claims() -> None:
    prompt = ScriptWriter(FakeLLM(), "m", ["guaranteed"]).build_prompt(
        tool_pages(), "tool_spotlight", has_affiliate=True
    )
    assert "ONLY source of facts" in prompt and "price" in prompt and "guaranteed" in prompt
    assert "link is in the description" in prompt


def test_fact_check_rewrite_then_reject(env: Env) -> None:
    env.llm.fact_supported = False
    env.sources = [FakeSource("hackernews", candidates(1))]
    video = env.app().produce(count=1)[-1]
    assert video.state == VideoState.REJECTED.value
    assert "unsupported claim after rewrite" in (video.reject_reason or "")
    assert env.llm.calls["script"] == 2


# ------------------------------------------------------------------ voice, b-roll, music


def test_voice_rotation_never_three_in_a_row() -> None:
    voices = ["a", "b", "c"]
    recent: list[str] = []
    for _ in range(12):
        recent.append(pick_voice(voices, recent))
    assert all(not (recent[i] == recent[i + 1] == recent[i + 2]) for i in range(len(recent) - 2))
    assert pick_voice(["a", "b"], ["a", "a"]) == "b"


def test_pick_clips_never_reuses_recent_ids() -> None:
    stock = FakeStock()
    first = pick_clips(stock, ["a", "b"], set())
    second = pick_clips(stock, ["a", "b"], {c.key for c in first})
    assert len(first) == 2 and not {c.key for c in first} & {c.key for c in second}


def test_music_not_used_in_last_5(tmp_path: Path) -> None:
    for i in range(6):
        (tmp_path / f"t{i}.mp3").write_bytes(b"x")
    recent = [f"t{i}.mp3" for i in range(5)]
    assert pick_music(tmp_path, recent).name == "t5.mp3"  # type: ignore[union-attr]
    assert pick_music(tmp_path / "missing", []) is None


def test_broll_credit_in_caption() -> None:
    caption = build_caption("Hi", ["#ai"], ["https://t.test"], True, [("Jane", "pexels"), ("Bob", "pixabay")])
    assert "Links may earn me a commission." in caption
    assert "Stock video: Jane (Pexels), Bob (Pixabay)" in caption


def test_hashtags_lead_with_the_tool_name_and_keep_the_channel_tag() -> None:
    from reels_bot.publish.common import final_hashtags

    tags = final_hashtags(["#MeetingNotes", "#Productivity"], ["Compunity"], ["#AITools"])
    assert tags[0] == "#Compunity"  # YouTube shows the first three above the title
    assert tags == ["#Compunity", "#MeetingNotes", "#Productivity", "#AITools"]


def test_hashtags_drop_case_duplicates_shorts_and_punctuation() -> None:
    from reels_bot.publish.common import final_hashtags

    tags = final_hashtags(["#AItools", "#Shorts", "#time-tracking", "#heytimer", "#"], ["HeyTimer"], ["#AITools"])
    assert tags == ["#HeyTimer", "#timetracking", "#AITools"]


def test_hashtags_cover_both_tools_and_stay_within_the_limit() -> None:
    from reels_bot.publish.common import MAX_HASHTAGS, final_hashtags

    script_tags = ["#One", "#Two", "#Three", "#Four", "#Five"]
    tags = final_hashtags(script_tags, ["Heytimer", "Technic dev"], ["#AITools"])
    assert len(tags) == MAX_HASHTAGS
    assert tags[:2] == ["#Heytimer", "#TechnicDev"] and tags[-1] == "#AITools"


@pytest.mark.parametrize(
    ("name", "domain", "brand"),
    [
        ("HeyTimer", "heytimer.app", "HeyTimer"),  # short name: keep its spelling
        ("Technic dev", "technic.dev", "Technic dev"),
        ("Kyde: A deterministic anomaly detector for AI agents", "kyde.com", "Kyde"),  # headline: brand from site
        ("A deterministic anomaly detector for nondeterministic AI agents", "kyde.com", "Kyde"),
        ("Transcribe meetings with local AI", "compunity.ai", "Compunity"),
        ("Show off your side project with this long headline", "coolapp.github.io", "Coolapp"),
        ("A tracker of what changes in AI tools", "www.example.co.uk", "Example"),
    ],
)
def test_brand_name_prefers_a_short_name_else_the_domain(name: str, domain: str, brand: str) -> None:
    from reels_bot.publish.common import brand_name

    assert brand_name(name, domain) == brand


def test_caption_and_youtube_tags_use_the_final_hashtags(env: Env) -> None:
    env.sources = [FakeSource("hackernews", candidates(1))]
    bot = env.app()
    video = bot.produce(count=1)[-1]
    from reels_bot.publish.common import tool_hashtag

    tool = bot.producer.brands_of(video)[0]
    tool_tag = tool_hashtag(tool)
    caption = bot.producer.caption_for(video)
    request = bot.publisher.request_for(video, "youtube")
    assert tool_tag in caption and "#AITools" in caption
    assert request.tags[0] == tool_tag.lstrip("#") and tool in request.tags


def test_prompt_asks_for_content_and_discovery_hashtags() -> None:
    text = (ROOT / "src/reels_bot/script/prompts/script.txt").read_text(encoding="utf-8")
    assert "tool's name" in text and "people search" in text and "#Shorts" in text


PIXABAY_HIT = {
    "id": 125,
    "pageURL": "https://pixabay.com/videos/id-125/",
    "duration": 9,
    "user": "Bob",
    "videos": {
        "large": {"url": "https://cdn.pixabay.test/125_large.mp4", "width": 3840, "height": 2160},
        "medium": {"url": "https://cdn.pixabay.test/125_medium.mp4", "width": 1920, "height": 1080},
        "small": {"url": "https://cdn.pixabay.test/125_small.mp4", "width": 1280, "height": 720},
    },
}


def test_pixabay_search_picks_4k_file_and_tags_source() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        low = {**PIXABAY_HIT, "id": 126, "videos": {"medium": PIXABAY_HIT["videos"]["medium"]}}  # type: ignore[index]
        return httpx.Response(200, json={"total": 2, "hits": [PIXABAY_HIT, low]})

    client = PixabayClient(HttpClient(transport=httpx.MockTransport(handler)), "k")
    clips = client.search("laptop typing")
    assert seen[0].url.params["q"] == "laptop typing" and seen[0].url.params["safesearch"] == "true"
    assert len(clips) == 1, "a clip with no file at least 1280 px tall is skipped"
    clip = clips[0]
    assert (clip.source, clip.key, clip.height) == ("pixabay", "pixabay:125", 2160)
    assert clip.download_url.endswith("125_large.mp4") and clip.creator == "Bob"


def test_pixabay_needs_key() -> None:
    with pytest.raises(RuntimeError, match="PIXABAY_API_KEY"):
        PixabayClient(HttpClient(), "")


class _BrokenStock:
    def search(self, query: str) -> list[StockClip]:
        raise RuntimeError("down")

    def download(self, clip: StockClip, dst: Path) -> None:
        raise AssertionError("not used")


def test_multistock_skips_a_failing_site_and_downloads_from_the_right_one(tmp_path: Path) -> None:
    good = FakeStock()
    multi = MultiStock({"pixabay": _BrokenStock, "pexels": lambda: good})
    clips = multi.search("desk")
    assert clips and all(c.source == "pexels" for c in clips)
    multi.download(clips[0], tmp_path / "a.mp4")
    assert good.downloads == [clips[0].clip_id]
    with pytest.raises(RuntimeError, match="All stock video sites failed"):
        MultiStock({"pixabay": _BrokenStock}).search("desk")
    with pytest.raises(NoStockSource):
        MultiStock({})


# ------------------------------------------------------------------ render timeline (FR-RND-3)


def segments(lengths: list[float]) -> list[SegmentTiming]:
    out, t = [], 0.0
    kinds = ["hook", "point", "point", "point", "cta"]
    for i, length in enumerate(lengths):
        out.append(SegmentTiming(i, kinds[i], "x", t, t + length))
        t += length + 0.25
    return out


def test_timeline_spotlight_layout() -> None:
    segs = segments([2.5, 8, 8, 8, 3])
    rec = RecordingInfo("rec_0/recording.mp4", 28, [PointTiming(i, 2 + 4 * i, 5 + 4 * i, True) for i in range(3)])
    tl = build_timeline("tool_spotlight", segs, ["a", "b", "c"], [0, 0, 0], [rec], ["broll_0.mp4"], "hook", "cta")
    kinds = [s.kind for s in tl.shots]
    # The hook opens on the tool itself: the judge marked every stock-footage opening as generic.
    assert kinds == ["recording", "recording", "recording", "recording", "broll"]
    assert tl.shots[0].end >= 3.0 and tl.shots[0].text == "hook"
    assert tl.shots[-1].layers[0].src == "broll_0.mp4"
    assert tl.shots[-1].duration <= 4.5  # CTA in the last 3-4 seconds
    assert tl.recording_share() >= 0.5
    assert tl.shots[2].layers[0].src_from == 6.0  # starts at point 2's highlight


def test_timeline_split_screen_for_vs() -> None:
    segs = segments([2.5, 8, 8, 8, 3])
    recs = [RecordingInfo(f"rec_{i}/recording.mp4", 25, [], i) for i in range(2)]
    tl = build_timeline("tool_vs_tool", segs, ["a", "b", "c"], [0, 1, 0], recs, [], "hook", "cta")
    assert [s.kind for s in tl.shots][1:4] == ["split", "split", "split"]
    assert len(tl.shots[1].layers) == 2


def test_short_recording_is_slowed_not_cut() -> None:
    segs = segments([3, 12, 12, 12, 3])
    rec = RecordingInfo("r.mp4", 8, [], 0)
    tl = build_timeline("tool_spotlight", segs, ["a", "b", "c"], [0, 0, 0], [rec], [], "h", "c")
    assert all(layer.playback_rate >= 0.5 for s in tl.shots for layer in s.layers)


# ------------------------------------------------------------------ QA (FR-QA-1..4)


def test_probe_problems(env: Env) -> None:
    from reels_bot.interfaces import ProbeInfo

    q = env.config.quality
    assert checks.probe_problems(ProbeInfo(1080, 1920, 30, 35, True, 10_000_000, "h264", "aac"), q) == []
    bad = checks.probe_problems(ProbeInfo(720, 1280, 25, 70, False, 200_000_000, "hevc", "opus"), q)
    assert len(bad) == 7


def test_silence_and_transcript() -> None:
    assert checks.silence_problems([(3.0, 4.0)]) == []
    assert checks.silence_problems([(3.0, 5.0)])
    assert checks.transcript_overlap("it has 3 tools", "It has three tools.") == 1.0
    assert checks.transcript_problems("totally different words", "the script narration here")


def test_affiliate_needs_disclosure() -> None:
    assert checks.content_problems("no disclosure", True, "x", [], 1.0, 0.5) == ["affiliate link without disclosure"]


# ------------------------------------------------------------------ publishing helpers


def test_links_and_titles() -> None:
    url = with_utm("https://tool.test/?ref=abc", 42)
    assert "ref=abc" in url and "utm_content=42" in url
    assert youtube_title("x" * 120).endswith(" #Shorts") and len(youtube_title("x" * 120)) <= 100


def test_error_classifiers() -> None:
    quota = json.dumps({"error": {"errors": [{"reason": "quotaExceeded"}]}})
    assert classify_google_error(403, quota) == "quota"
    assert classify_google_error(503, "") == "temporary"
    assert classify_google_error(401, "") == "account"
    assert classify_meta_error(400, {"error": {"code": 368, "message": "blocked"}}) == "policy"
    assert classify_meta_error(400, {"error": {"code": 190, "message": "expired"}}) == "account"
    assert classify_meta_error(400, {"error": {"code": 4, "message": "rate"}}) == "quota"
    assert classify_meta_error(500, {}) == "temporary"


def test_facebook_three_step_upload(tmp_path: Path) -> None:
    from reels_bot.interfaces import PublishRequest
    from reels_bot.publish.facebook import FacebookClient

    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        body = request.content.decode(errors="ignore")
        if url.endswith("/video_reels") and '"upload_phase": "start"' in body.replace('":"', '": "'):
            seen.append("start")
            return httpx.Response(
                200, json={"video_id": "v9", "upload_url": "https://rupload.facebook.com/video-upload/v9"}
            )
        if "rupload.facebook.com" in url:
            assert request.headers["offset"] == "0" and request.headers["Authorization"].startswith("OAuth ")
            seen.append("upload")
            return httpx.Response(200, json={"success": True})
        if url.endswith("/video_reels"):
            assert "upload_phase=finish" in body and "video_state=PUBLISHED" in body and "is_ai_generated=true" in body
            seen.append("finish")
            return httpx.Response(200, json={"success": True})
        return httpx.Response(200, json={"permalink_url": "/reel/v9"})

    store = TokenStore(tmp_path)
    store.save("facebook", {"page_token": "EAAtest", "page_id": "123"})
    client = FacebookClient(HttpClient(transport=httpx.MockTransport(handler)), store, "123", lambda: 0)
    video = tmp_path / "f.mp4"
    video.write_bytes(b"1")
    result = client.publish(PublishRequest(1, video, "T", "D", [], True, ""))
    assert seen == ["start", "upload", "finish"] and result.url == "https://www.facebook.com/reel/v9"
    limited = FacebookClient(HttpClient(transport=httpx.MockTransport(handler)), store, "123", lambda: 29)
    with pytest.raises(PublishError) as err:
        limited.publish(PublishRequest(1, video, "T", "D", [], True, ""))
    assert err.value.kind == "limit"


def test_instagram_skips_when_limit_reached(tmp_path: Path) -> None:
    from reels_bot.interfaces import PublishRequest
    from reels_bot.publish.instagram import InstagramClient

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"quota_usage": 100, "config": {"quota_total": 100}}]})

    store = TokenStore(tmp_path)
    store.save("instagram", {"access_token": "IGQ", "user_id": "1"})
    client = InstagramClient(HttpClient(transport=httpx.MockTransport(handler)), store)
    with pytest.raises(PublishError) as err:
        client.publish(PublishRequest(1, tmp_path / "x.mp4", "T", "D", [], False, ""))
    assert err.value.kind == "limit"


# ------------------------------------------------------------------ tokens (FR-TOK-1..2)


def test_token_store_roundtrip(tmp_path: Path) -> None:
    store = TokenStore(tmp_path / "tokens")
    store.save("x", {"a": 1})
    assert store.load("x") == {"a": 1} and store.load("missing") is None


def test_meta_token_refresh_and_expiry_alert(tmp_path: Path) -> None:
    now = datetime(2026, 12, 13, tzinfo=UTC)
    store = TokenStore(tmp_path)
    store.save(
        "instagram",
        {
            "access_token": "old",
            "user_id": "1",
            "expires_at": (now + timedelta(days=10)).isoformat(),
            "refreshed_at": (now - timedelta(days=50)).isoformat(),
        },
    )
    ok = HttpClient(
        transport=httpx.MockTransport(
            lambda r: httpx.Response(200, json={"access_token": "new", "expires_in": 5184000})
        )
    )
    alerter = FakeAlerter()
    assert refresh_meta_tokens(ok, store, alerter, now) == ["instagram token refreshed"]
    assert store.load("instagram")["access_token"] == "new" and alerter.messages == []  # type: ignore[index]
    store.save(
        "instagram", {"access_token": "old", "user_id": "1", "expires_at": (now + timedelta(days=5)).isoformat()}
    )
    fail = HttpClient(transport=httpx.MockTransport(lambda r: httpx.Response(400, json={"error": {"code": 190}})))
    notes = refresh_meta_tokens(fail, store, alerter, now)
    assert "instagram expiry alert" in notes and "expires in 5 days" in alerter.messages[0]


def test_code_from_redirect() -> None:
    assert code_from_redirect("https://localhost/?code=AbC#_") == "AbC"
    assert code_from_redirect("xyz") == "xyz"


# ------------------------------------------------------------------ scheduling (FR-SCH-1..3, FR-GATE-5)


def test_slots_in_audience_time_zone() -> None:
    slots = slot_times_for_day(datetime(2026, 12, 14).date(), ["08:30", "19:30"], "America/New_York", 2)
    assert slots == [datetime(2026, 12, 14, 13, 30), datetime(2026, 12, 15, 0, 30)]
    nxt = next_free_slot(datetime(2026, 12, 14, 14, 0), set(), ["08:30", "19:30"], "America/New_York", 1)
    assert nxt == datetime(2026, 12, 15, 13, 30)


def test_lock_blocks_overlap(tmp_path: Path) -> None:
    lock = tmp_path / "x.lock"
    with file_lock(lock), pytest.raises(LockBusy), file_lock(lock):
        pass
    assert not lock.exists()


def test_missed_slots_post_only_one_late_video(env: Env) -> None:
    bot = env.app()
    bot.produce(count=3)
    queued = env.repo.videos_in([VideoState.QUEUED])
    assert len(queued) == 3
    env.clock.now = max(v.slot_at for v in queued) + timedelta(hours=2)  # PC was off for days
    env.app().publish_due()
    assert len(env.publishers["youtube"].uploads) == 1, "never a burst"
    remaining = env.repo.videos_in([VideoState.QUEUED])
    assert all(v.slot_at > env.clock.now for v in remaining)


def test_produce_target_is_next_day_plus_spare(env: Env) -> None:
    bot = env.app()
    bot.produce()
    assert len(env.repo.videos_in([VideoState.QUEUED])) == 2  # 1 post/day + 1 spare
    bot.produce()
    assert len(env.repo.videos_in([VideoState.QUEUED])) == 2


def test_two_posts_a_day_only_after_clean_14_days() -> None:
    now = datetime(2026, 12, 30)
    assert effective_posts_per_day(2, None, now - timedelta(days=20), now) == 2
    assert effective_posts_per_day(2, now - timedelta(days=3), now - timedelta(days=20), now) == 1
    assert effective_posts_per_day(2, None, now - timedelta(days=5), now) == 1
    assert effective_posts_per_day(1, None, now - timedelta(days=50), now) == 1


# ------------------------------------------------------------------ safety (P3)


def test_gate_decision() -> None:
    assert decide({"hook": 7, "clarity": 7, "usefulness": 7, "visual": 7}, 7, 5)
    assert not decide({"hook": 10, "clarity": 10, "usefulness": 10, "visual": 4}, 7, 5)


def test_duplicate_math() -> None:
    a = [1.0, 0.0, 1.0]
    assert unpack(pack(a)) == a and cosine(a, a) == pytest.approx(1.0)
    assert is_duplicate(a, [[1.0, 0.0, 0.9]], 0.85) and not is_duplicate(a, [[0.0, 1.0, 0.0]], 0.85)


def test_three_failures_pause_and_queue_cap(env: Env) -> None:
    ks = KillSwitch(env.repo, env.config.killswitch, env.alerter, env.clock)
    for i in range(3):
        idea = env.repo.add_idea(name="x", url="u", domain=f"d{i}", source="s", source_score=0)
        video = env.repo.create_video(idea.id, "tool_spotlight")
        env.repo.upsert_post(video.id, "youtube", status="failed")
    ks.check_consecutive_failures()
    assert ks.is_paused()
    bot = env.app()
    assert bot.producer.target_new(10) == 5, "at most 5 queued while paused"


def test_views_drop_pauses(env: Env) -> None:
    ks = KillSwitch(env.repo, env.config.killswitch, env.alerter, env.clock)
    now = env.clock.now
    for i, (age, views) in enumerate([(10, 1000), (3, 100)]):
        idea = env.repo.add_idea(name="x", url="u", domain=f"v{i}", source="s", source_score=0)
        video = env.repo.create_video(idea.id, "tool_spotlight")
        post = env.repo.upsert_post(video.id, "youtube", status="posted", posted_at=now - timedelta(days=age))
        env.repo.add_stat(post_id=post.id, checkpoint="48h", views=views, collected_at=now)
    ks.check_views_drop(now)
    assert ks.state(now).kind == "views_drop"


# ------------------------------------------------------------------ formats, stats, ops


def test_choose_format_rules() -> None:
    enabled = ["tool_spotlight", "hidden_feature", "three_tools", "tool_vs_tool"]
    assert choose_format("three_tools", "tool_spotlight", enabled, 5) == "three_tools"
    assert choose_format("tool_spotlight", "tool_spotlight", enabled, 5) != "tool_spotlight"
    assert choose_format("three_tools", None, enabled, 1) in {"tool_spotlight", "hidden_feature"}


def test_collect_stats_and_weekly_report(env: Env) -> None:
    bot = env.app()
    video = bot.produce(count=1)[0]
    env.clock.now = video.slot_at + timedelta(minutes=1)
    env.app().publish_due()
    env.clock.now += timedelta(days=8)
    assert env.app().collect_stats() == 2  # 48h and 7d checkpoints
    reports = list((env.tmp / "data" / "reports").glob("*.md"))
    assert reports and "Posts published" in reports[0].read_text(encoding="utf-8")


def test_cleanup_removes_old_work_dirs(env: Env) -> None:
    bot = env.app()
    video = bot.produce(count=1)[0]
    env.repo.transition(video.id, VideoState.POSTED, posted_at=env.clock.now)
    work = env.tmp / "work" / str(video.id)
    assert work.exists()
    env.clock.now += timedelta(days=8)
    assert env.app().cleanup() == 1 and not work.exists()


def test_status_report_and_summary(env: Env) -> None:
    bot = env.app()
    bot.produce(count=1)
    report = bot.status()
    assert len(report.queue) == 1 and not report.paused
    assert any(service == "gemini" or service for service, _, _ in report.usage) or report.usage == []
    assert "daily summary" in env.alerter.messages[-1]


def test_failed_stage_retries_then_rejects(env: Env) -> None:
    class BrokenRenderer:
        def render(self, composition: str, props_path: Path, out_path: Path) -> None:
            raise RuntimeError("renderer crashed")

    env.sources = [FakeSource("hackernews", candidates(1))]
    bot = env.app(renderer=BrokenRenderer())
    video = bot.produce(count=1)[-1]
    assert video.state == VideoState.FAILED.value and video.last_good_state == VideoState.BROLL_READY.value
    bot.produce(count=0)
    video = bot.produce(count=0)[-1]
    assert video.state == VideoState.REJECTED.value and "failed 3 times" in (video.reject_reason or "")


def _gemini_429(message: str, quota_id: str) -> Exception:
    from google.genai import errors

    details = [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": quota_id}]}]
    body = {"error": {"code": 429, "message": message, "status": "RESOURCE_EXHAUSTED", "details": details}}
    return errors.ClientError(429, body)


def test_gemini_daily_quota_is_not_retried() -> None:
    from reels_bot.gemini import GeminiClient, QuotaExhausted

    sleeps: list[float] = []
    client = GeminiClient("test-key", None, daily_limit=100, sleep=sleeps.append)
    exc = _gemini_429("Generate content requests per day limit exceeded", "GenerateRequestsPerDayPerProjectPerModel")

    def call() -> None:
        raise exc

    with pytest.raises(QuotaExhausted):
        client._call("generate:judge", call)
    assert sleeps == []  # retrying a daily limit only wastes time


def test_gemini_per_minute_limit_is_still_retried() -> None:
    from reels_bot.gemini import GeminiClient, LLMError, QuotaExhausted

    sleeps: list[float] = []
    client = GeminiClient("test-key", None, daily_limit=100, sleep=sleeps.append)
    exc = _gemini_429("Requests per minute limit exceeded", "GenerateRequestsPerMinutePerProjectPerModel")

    def call() -> None:
        raise exc

    with pytest.raises(LLMError) as err:
        client._call("generate:judge", call)
    assert not isinstance(err.value, QuotaExhausted) and len(sleeps) > 0


def test_quota_exhausted_stops_the_run_without_spending_an_attempt(env: Env) -> None:
    from reels_bot.gemini import QuotaExhausted

    class QuotaLLM(FakeLLM):
        def generate_json(self, model, prompt, schema, images=None):  # type: ignore[no-untyped-def]
            if prompt.startswith("You are a strict reviewer"):
                raise QuotaExhausted("Gemini daily quota used up")
            return super().generate_json(model, prompt, schema, images)

    env.llm = QuotaLLM()
    env.sources = [FakeSource("hackernews", candidates(4))]
    bot = env.app()
    videos = bot.produce(count=1)
    assert len(videos) == 1  # no new video is started once the day's quota is gone
    video = videos[0]
    assert video.state == VideoState.FAILED.value and video.attempts == 0
    assert video.last_good_state == VideoState.RENDERED.value  # resumes at the judge next run


# ---------------------------------------------------------------- captions
@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_decode_audio_returns_16k_mono_float32(tmp_path: Path) -> None:
    np = pytest.importorskip("numpy")
    from reels_bot.captions.whisper import SAMPLE_RATE, decode_audio

    # Arrange: 0.5 s stereo tone at 44.1 kHz (the decoder must resample and downmix)
    wav = tmp_path / "tone.wav"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=0.5:sample_rate=44100",
            "-ac",
            "2",
            str(wav),
        ],
        check=True,
    )

    # Act
    samples = decode_audio(wav)

    # Assert
    assert samples.dtype == np.float32 and samples.ndim == 1
    assert abs(len(samples) - SAMPLE_RATE // 2) < 200
    assert 0.05 < float(np.abs(samples).max()) <= 1.0


def test_transcriber_passes_decoded_samples_not_a_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from reels_bot.captions import whisper

    received: list[object] = []

    class FakeModel:
        def transcribe(self, audio: object, **_kw: object) -> tuple[list[object], None]:
            received.append(audio)
            word = SimpleNamespace(word=" Hello", start=0.1234, end=0.5)
            return [SimpleNamespace(words=[word])], None

    monkeypatch.setattr(whisper, "decode_audio", lambda path: f"samples:{path.name}")
    transcriber = whisper.WhisperTranscriber()
    transcriber._model = FakeModel()

    words = transcriber.transcribe(tmp_path / "voice.wav")

    assert received == ["samples:voice.wav"]
    assert [(w.text, w.start_s, w.end_s) for w in words] == [("Hello", 0.123, 0.5)]


# ---------------------------------------------------------------- recording size
def test_recording_size_matches_viewport_so_the_page_fills_the_frame() -> None:
    # Playwright records in CSS pixels and only scales down: a video size larger than the
    # viewport leaves the page in the top-left corner with grey padding around it.
    from reels_bot.record.recorder import VIDEO_SIZE, VIEWPORT

    assert VIDEO_SIZE == VIEWPORT
    assert VIEWPORT["width"] * 16 == VIEWPORT["height"] * 9  # 9:16, so upscaling to 1080x1920 needs no crop


def test_vertical_filter_upscales_with_lanczos() -> None:
    from reels_bot.media import VERTICAL_FILTER

    assert "flags=lanczos" in VERTICAL_FILTER and "force_original_aspect_ratio=increase" in VERTICAL_FILTER


# ---------------------------------------------------------------- script length feedback
def _narration_problem(script_data: dict[str, object]) -> str:
    problems = validate_script(Script.model_validate(script_data), tool_pages(), [], "tool_spotlight")
    return next(p for p in problems if "FR-SCR-3" in p)


def test_length_problem_says_how_many_words_to_cut() -> None:
    data = make_script("tool_spotlight", 1, filler=" " + "extra " * 20)
    words = word_count(Script.model_validate(data).narration_text())

    assert f"cut at least {words - 110} words" in _narration_problem(data)


def test_length_problem_says_how_many_words_to_add() -> None:
    data = make_script("tool_spotlight", 1)
    for p in data["points"]:  # type: ignore[union-attr]
        p["narration"] = "It is short."
    words = word_count(Script.model_validate(data).narration_text())

    assert f"add at least {75 - words} words" in _narration_problem(data)


def test_prompt_gives_word_targets_inside_the_limits() -> None:
    prompt = ScriptWriter(FakeLLM(), "m", []).build_prompt(tool_pages(), "tool_spotlight")

    assert "aim for about 90" in prompt and "aim for 8" in prompt


def test_recorder_context_ignores_page_csp_for_highlight_styles(tmp_path: Path) -> None:
    from reels_bot.record.recorder import VIDEO_SIZE, VIEWPORT, recording_context_options

    options = recording_context_options(tmp_path)

    assert options["bypass_csp"] is True
    assert options["viewport"] == VIEWPORT and options["record_video_size"] == VIDEO_SIZE
    assert options["record_video_dir"] == str(tmp_path)


def test_tiktok_caption_has_no_links_and_stays_within_tiktoks_limit() -> None:
    from reels_bot.publish.common import TIKTOK_CAPTION_MAX, tiktok_caption

    caption = tiktok_caption("Try this. See https://x.test now", ["#Kyde", "#AITools"], link_in_bio=True)
    assert "https://" not in caption and "x.test" not in caption
    assert caption.endswith("#Kyde #AITools #TechTok") and "Link in bio" in caption
    assert len(tiktok_caption("a" * 5000, ["#Kyde"], link_in_bio=False)) <= TIKTOK_CAPTION_MAX
