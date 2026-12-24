"""Daily limits, hashtags, keys, sign-in, the schedule, TikTok uploads and importing history."""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from reels_bot.config import ConfigError, Secrets, Settings, load_app_config
from reels_bot.dashboard import DashboardData, create_server
from reels_bot.dashboard.schedule import schedule_status, switch_schedule
from reels_bot.dashboard.setup import SetupRoutes
from reels_bot.dashboard.signin import Ask, SignIn, SignInError
from reels_bot.db.models import VideoState
from reels_bot.db.repo import Repo
from reels_bot.gemini import GeminiClient, LLMError, QuotaExhausted
from reels_bot.ops.env_edit import EnvError, env_summary, read_env, write_env
from reels_bot.ops.history_import import import_history
from reels_bot.ops.settings_edit import save_settings
from reels_bot.publish.hashtags import MAX_HASHTAGS, brand_name, final_hashtags, tool_hashtag
from reels_bot.publish.tiktok import CAPTION_MAX, tiktok_caption
from reels_bot.recovery import diagnose
from tests.conftest import ROOT, Env
from tests.fakes import FakeLLM, FakeSource, candidates


class LimitedLLM(FakeLLM):
    """Runs out of the daily limit when a prompt starts with `at`."""

    at = "You are a strict reviewer"

    def generate_json(self, model: str, prompt: str, schema: dict[str, Any], images: list[bytes] | None = None) -> Any:
        if prompt.startswith(self.at):
            raise QuotaExhausted("Gemini generate: daily free limit used up")
        return super().generate_json(model, prompt, schema, images)


# --------------------------------------------------------------- daily limits


def _gemini_429(quota_id: str) -> Exception:
    from google.genai import errors

    details = [{"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [{"quotaId": quota_id}]}]
    body = {"error": {"code": 429, "message": "Quota exceeded", "status": "RESOURCE_EXHAUSTED", "details": details}}
    return errors.ClientError(429, body)


@pytest.mark.parametrize(
    ("quota_id", "daily"),
    [("GenerateRequestsPerDayPerProjectPerModel", True), ("GenerateRequestsPerMinutePerProjectPerModel", False)],
)
def test_only_the_daily_gemini_limit_stops_without_retrying(quota_id: str, daily: bool) -> None:
    sleeps: list[float] = []
    client = GeminiClient("test-key", None, daily_limit=100, sleep=sleeps.append)

    def call() -> None:
        raise _gemini_429(quota_id)

    with pytest.raises(LLMError) as err:
        client._call("generate:judge", call)
    assert isinstance(err.value, QuotaExhausted) is daily
    assert bool(sleeps) is not daily


def test_daily_limit_parks_the_video_and_the_next_run_finishes_it(env: Env) -> None:
    env.llm = LimitedLLM()
    env.sources = [FakeSource("hackernews", candidates(4))]
    videos = env.app().produce(count=2)
    assert len(videos) == 1  # no other video is started
    parked = videos[0]
    assert parked.state == VideoState.FAILED.value and parked.attempts == 0
    diagnosis = diagnose(parked, [])
    assert diagnosis is not None and diagnosis.title == "Daily free limit reached"

    env.llm = FakeLLM()
    assert env.app().produce(count=0)[0].state == VideoState.QUEUED.value


def test_daily_limit_while_scoring_keeps_the_ideas(env: Env) -> None:
    env.llm = LimitedLLM()
    env.llm.at = "You review AI tools"
    env.sources = [FakeSource("hackernews", candidates(4))]
    assert env.app().produce(count=1) == []
    assert len(env.repo.ideas_with_status("new")) == 4 and not env.repo.ideas_with_status("skipped")


def test_retrying_several_videos_stops_at_the_daily_limit(env: Env) -> None:
    ids = []
    for n in range(2):
        idea = env.repo.add_idea(name=f"T{n}", url=f"https://t{n}.example", domain=f"t{n}.example", source="x")
        ids.append(env.repo.create_video(idea.id, "tool_spotlight").id)
    env.llm = LimitedLLM()
    env.llm.at = "You write scripts"
    for video_id, n in zip(ids, range(2), strict=True):
        tools = [{"idea_id": n + 1, "name": "T", "url": "https://t.example", "domain": "t.example", "page_text": ""}]
        env.repo.update_video(video_id, tools_json=json.dumps(tools))
    assert [v.id for v in env.app().retry(ids)] == ids[:1]


# ------------------------------------------------------------------- hashtags


def test_hashtags_lead_with_the_tool_and_keep_the_channel_tag() -> None:
    tags = final_hashtags(["#AItools", "#Shorts", "#Meeting-Notes", "#compunity", "#"], ["Compunity"], ["#AITools"])
    assert tags == ["#Compunity", "#MeetingNotes", "#AITools"]


def test_hashtags_stay_within_the_limit() -> None:
    tags = final_hashtags(["#One", "#Two", "#Three", "#Four", "#Five"], ["Heytimer", "Technic dev"], ["#AITools"])
    assert len(tags) == MAX_HASHTAGS
    assert tags[:2] == ["#Heytimer", "#TechnicDev"] and tags[-1] == "#AITools"


@pytest.mark.parametrize(
    ("name", "domain", "brand"),
    [
        ("HeyTimer", "heytimer.app", "HeyTimer"),
        ("Kyde: A deterministic anomaly detector for AI agents", "kyde.com", "Kyde"),
        ("Transcribe meetings with local AI", "compunity.ai", "Compunity"),
        ("Show off your side project with this long headline", "coolapp.github.io", "Coolapp"),
        ("A tracker of what changes in AI tools", "www.example.co.uk", "Example"),
    ],
)
def test_brand_name_prefers_a_short_name_else_the_domain(name: str, domain: str, brand: str) -> None:
    assert brand_name(name, domain) == brand


def test_caption_and_youtube_tags_use_the_final_hashtags(env: Env) -> None:
    bot = env.app()
    video = bot.produce(count=1)[-1]
    tag = tool_hashtag(bot.producer.brands_of(video)[0])
    caption = bot.producer.caption_for(video)
    assert tag in caption and "#AITools" in caption
    assert bot.publisher.request_for(video, "youtube").tags[0] == tag.lstrip("#")


# ----------------------------------------------------------------------- keys


def test_keys_are_saved_without_touching_other_lines(tmp_path: Path) -> None:
    path = tmp_path / ".env"
    path.write_text("# my keys\nGEMINI_API_KEY=old\nOTHER=1\n", encoding="utf-8")
    write_env(path, {"GEMINI_API_KEY": "new-key-12345", "SMTP_APP_PASSWORD": 'a b"c#d\\e'})
    assert path.read_text(encoding="utf-8").startswith("# my keys\nGEMINI_API_KEY=new-key-12345\nOTHER=1\n")
    assert read_env(path)["SMTP_APP_PASSWORD"] == 'a b"c#d\\e'
    assert "new-key-12345" not in json.dumps(env_summary(path))


@pytest.mark.parametrize("bad", [{"PATH": "x"}, {"GEMINI_API_KEY": "a\nB=1"}, {"GEMINI_API_KEY": "${HOME}"}])
def test_bad_keys_are_refused_and_nothing_is_written(tmp_path: Path, bad: dict[str, str]) -> None:
    with pytest.raises(EnvError):
        write_env(tmp_path / ".env", bad)
    assert not (tmp_path / ".env").exists()


def _routes(env: Env, **kwargs: Any) -> SetupRoutes:
    return SetupRoutes(DashboardData(env.services().settings, env.repo), **kwargs)


def _post(routes: SetupRoutes, route: str, body: dict[str, Any]) -> tuple[dict[str, Any], int]:
    reply = routes.post(route, body)
    assert reply is not None
    return reply


def test_client_file_and_keys_reach_the_running_studio(env: Env) -> None:
    routes = _routes(env)
    assert _post(routes, "/api/setup/youtube-client", {"content": '{"web": {}}'})[1] == 400
    assert _post(routes, "/api/setup/signin", {"platform": "youtube"})[1] == 409  # nothing to sign in with yet
    assert _post(routes, "/api/setup/youtube-client", {"content": '{"installed": {}}'})[1] == 200
    _post(routes, "/api/setup/keys", {"values": {"GEMINI_API_KEY": "secret-value-9876"}})
    summary = routes.get("/api/setup")
    assert summary is not None and summary[0]["youtube_client"] is True
    assert "secret-value" not in json.dumps(summary[0])
    assert routes.data.settings.secrets.gemini_api_key == "secret-value-9876"


# -------------------------------------------------------------------- sign-in


def _until(signin: SignIn, status: str) -> None:
    for _ in range(200):
        if signin.attempt.status == status:
            return
        time.sleep(0.01)
    raise AssertionError(f"sign-in is {signin.attempt.status}, not {status}")


def test_signin_waits_for_the_pasted_address() -> None:
    signin, got = SignIn(), []

    def flow(ask: Ask) -> None:
        got.append(ask("Open https://example.com/login and paste the address"))

    signin.start("instagram", flow)
    _until(signin, "waiting")
    assert signin.attempt.link == "https://example.com/login"
    with pytest.raises(SignInError):
        signin.start("youtube", flow)
    with pytest.raises(SignInError):
        signin.answer("code only")
    signin.answer(" https://localhost/?code=1 ")
    _until(signin, "done")
    assert got == ["https://localhost/?code=1"]


def test_an_abandoned_signin_can_be_cancelled_and_cannot_touch_the_next_one() -> None:
    signin, release = SignIn(), threading.Event()
    signin.start("youtube", lambda ask: (release.wait(5), None)[1])
    signin.cancel()
    assert signin.attempt.status == "idle"
    signin.start("facebook", lambda ask: (ask("https://x.example"), None)[1])
    _until(signin, "waiting")
    release.set()
    time.sleep(0.05)
    assert signin.attempt.platform == "facebook" and signin.attempt.status == "waiting"
    signin.cancel()


# ------------------------------------------------------------------- schedule


def test_schedule_runs_the_install_script_as_admin() -> None:
    calls: list[list[str]] = []
    launch = lambda args, **_: calls.append(args)  # noqa: E731
    root = ROOT
    switch_schedule(root, True, "02:15", launch)
    switch_schedule(root, False, "02:15", launch)
    assert "-Verb RunAs" in calls[0][-1] and "-ProduceTime 02:15" in calls[0][-1]
    assert calls[1][-1].endswith("-Uninstall'")
    with pytest.raises(ValueError):
        switch_schedule(root, True, "2am; calc", launch)
    assert len(calls) == 2


def test_schedule_shows_why_the_last_change_failed(tmp_path: Path) -> None:
    log = tmp_path / "data" / "logs" / "schedule-setup.log"
    log.parent.mkdir(parents=True)
    log.write_text("Start\nFAILED: The user name or password is incorrect.\nEnd\n", encoding="utf-8-sig")
    assert schedule_status(tmp_path)["problem"] == "The user name or password is incorrect."


# --------------------------------------------------------------------- TikTok


def test_tiktok_caption_has_no_links_and_fits() -> None:
    text = tiktok_caption("Try it at https://x.example/a now " + "word " * 600, ["#Kyde"], True, "Affiliate link")
    assert "https://" not in text and "Link in bio." in text and "Affiliate link" in text
    assert text.endswith("#Kyde #TechTok") and len(text) <= CAPTION_MAX


def test_tiktok_upload_by_hand(env: Env) -> None:
    video = env.app().produce(count=1)[-1]
    shown: list[Path] = []
    routes = _routes(env, reveal=shown.append)
    kit, status = _post(routes, "/api/tiktok/kit", {"video_id": video.id})
    assert status == 200 and "#TechTok" in kit["caption"]
    assert shown == [Path(env.repo.assets(video.id, "render")[-1].path)]
    assert _post(routes, "/api/tiktok/done", {"video_id": video.id})[1] == 200
    post = env.repo.get_post(video.id, "tiktok")
    assert post is not None and post.status == "posted"
    assert env.repo.latest_publish_attempts(5) == []  # does not hide failed uploads from the kill switch
    assert env.repo.get_video(video.id).state == VideoState.QUEUED.value  # other platforms still go out

    shown[0].unlink()
    assert _post(routes, "/api/tiktok/kit", {"video_id": video.id})[1] == 409


# ------------------------------------------------------------- import history


def test_importing_history_blocks_repeats_and_runs_only_once(env: Env, tmp_path: Path) -> None:
    video = env.app().produce(count=1)[-1]
    env.app().publisher.publish_video(video)
    posted = env.repo.get_video(video.id)
    assert posted.state == VideoState.POSTED.value
    source = tmp_path / "data" / "reels.db"
    before = source.read_bytes()

    here = Repo.open(tmp_path / "here.db")
    here.add_idea(name="Other", url="https://other.example", domain="other.example", source="x")
    added = import_history(here, source)
    assert len(added) == 1 and import_history(here, source) == []
    copy = here.get_video(added[0])
    domain = here.get_idea(copy.idea_id).domain
    assert copy.state == VideoState.POSTED.value and copy.posted_at == posted.posted_at and copy.cleaned
    assert here.domain_used_since(domain, posted.created_at)
    assert json.loads(copy.tools_json)[0]["idea_id"] == copy.idea_id
    assert [p.url for p in here.posts_for_video(copy.id)] == [p.url for p in env.repo.posts_for_video(video.id)]
    assert source.read_bytes() == before  # the other copy is only read


def test_importing_from_a_missing_folder_says_so(env: Env, tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="No database"):
        import_history(env.repo, tmp_path / "nope" / "reels.db")


# ------------------------------------------------------------ settings, server


def test_new_settings_are_saved_to_the_config_file(tmp_path: Path) -> None:
    path = tmp_path / "config.yaml"
    path.write_bytes((ROOT / "config.yaml").read_bytes())
    changes = {
        "produce_at": "02:30",
        "alerts.channel": "telegram",
        "platforms.facebook.page_id": "12345",
        "channel_hashtags": ["#AITools", "#Tech"],
        "link_in_bio_url": "https://example.com/me",
    }
    save_settings(path, changes)
    config = load_app_config(path)
    assert (config.produce_at, config.alerts.channel) == ("02:30", "telegram")
    assert config.platforms.facebook.page_id == "12345" and config.channel_hashtags == ["#AITools", "#Tech"]
    for bad in ({"produce_at": "2am"}, {"alerts.channel": "fax"}, {"link_in_bio_url": "javascript:x"}):
        with pytest.raises(ConfigError):
            save_settings(path, bad)


def test_setup_routes_are_served_and_refuse_other_sites(env: Env) -> None:
    settings = env.services().settings
    data = DashboardData(Settings(settings.config, Secrets(), settings.paths), env.repo)
    server = create_server(data, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        assert httpx.get(f"{base}/api/setup").json()["accounts"][0]["platform"] == "youtube"
        assert "loadSetup" in httpx.get(f"{base}/setup.js").text
        body = {"values": {"GEMINI_API_KEY": "x"}}
        other = httpx.post(f"{base}/api/setup/keys", json=body, headers={"Origin": "https://evil.example"})
        assert other.status_code == 403 and not (settings.paths.root / ".env").exists()
    finally:
        server.shutdown()
        server.server_close()
