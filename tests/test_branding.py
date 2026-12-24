"""Introducing the product, linking to it, the branded thumbnail, and the music under the voice."""

from __future__ import annotations

import json
import shutil
import wave
from datetime import timedelta
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from reels_bot.control import VideoControl
from reels_bot.db.models import Video, VideoState
from reels_bot.interfaces import PageSnapshot, PublishError, RemoteStatus
from reels_bot.record.links import find_help_links
from reels_bot.render.remotion import MUSIC_LUFS
from reels_bot.render.starter_music import add_starter_music
from reels_bot.script.writer import Product, Script, ScriptWriter, ToolPage, product_problems
from tests.conftest import Env
from tests.fakes import FakeLLM, FakeMedia, FakePages, FakeRenderer, html_to_text, make_script, page_html


def _script(**updates: Any) -> Script:
    return Script.model_validate({**make_script("tool_spotlight", 1), **updates})


def _page(name: str = "Show HN: I built an email helper", domain: str = "mailmate.io") -> ToolPage:
    return ToolPage(1, name, f"https://{domain}", domain, html_to_text(page_html("tool_page.html")))


def _queued(env: Env, **overrides: Any) -> Video:
    return next(v for v in env.app(**overrides).produce(count=1) if v.state == VideoState.QUEUED.value)


# ----------------------------------------------------------- introduction


def test_video_ends_by_naming_and_describing_the_product() -> None:
    script = _script(products=[{"name": "MailMate", "summary": "an AI assistant that drafts your email replies."}])
    assert script.segments()[-1] == (
        "This is MailMate, an AI assistant that drafts your email replies. Follow for a new AI tool every single day."
    )


def test_a_summary_without_an_article_still_reads_well() -> None:
    script = _script(products=[{"name": "MailMate", "summary": "Email drafts from short notes"}])
    assert script.introduction() == "This is MailMate: Email drafts from short notes."


def test_every_tool_of_a_multi_tool_video_is_introduced() -> None:
    products = [{"name": n, "summary": "an email assistant"} for n in ("Alpha", "Beta", "Gamma")]
    text = _script(products=products).introduction()
    assert all(n in text for n in ("Alpha", "Beta", "Gamma")) and text.count("an email assistant") == 3


def test_scripts_saved_before_products_existed_still_load() -> None:
    old = make_script("tool_spotlight", 1)
    del old["products"], old["thumbnail_text"]
    script = Script.model_validate(old)
    assert script.segments()[-1] == old["cta"]


def test_product_name_must_come_from_the_page_not_the_headline() -> None:
    script = _script(products=[{"name": "InboxWizard", "summary": "an email assistant"}])
    assert "InboxWizard" in product_problems(script, [_page()])[0]
    assert product_problems(_script(), [_page()]) == []


def test_product_name_may_match_the_address_with_spaces() -> None:
    script = _script(products=[{"name": "Two Strangers", "summary": "an anonymous chat site"}])
    assert product_problems(script, [_page(domain="twostrangers.org")]) == []


def test_writer_asks_again_when_the_product_is_missing() -> None:
    missing = {**make_script("tool_spotlight", 1), "products": []}
    llm = FakeLLM(script_queue=[missing, make_script("tool_spotlight", 1)])
    script = ScriptWriter(llm, "m", []).write([_page()], "tool_spotlight")
    assert script.products == [Product(name="MailMate", summary="an AI assistant that drafts your email replies")]
    assert "product" in llm.prompts[1]


def test_introduction_is_fact_checked_and_shown_on_the_closing_card(env: Env) -> None:
    _queued(env)
    checked = next(p for p in env.llm.prompts if p.startswith("Check each narration"))
    assert "This is MailMate, an AI assistant" in checked
    _, props = env.renderer.renders[-1]
    assert props["tools"][0]["name"] == "MailMate"
    assert props["tools"][0]["summary"] == "an AI assistant that drafts your email replies"


# ------------------------------------------------------------------ links


def _snapshot(*anchors: str, url: str = "https://kyde.com/") -> PageSnapshot:
    return PageSnapshot(url, url, 200, "", "<body>" + "".join(anchors) + "</body>")


def test_documentation_is_found_on_the_products_own_page() -> None:
    links = find_help_links(
        _snapshot(
            '<a href="/pricing">Pricing</a>',
            '<a href="https://github.com/kyde/kyde">GitHub</a>',
            '<a href="https://docs.kyde.com/start?ref=nav#top"><span>Read the docs</span></a>',
        )
    )
    assert [(x.label, x.url) for x in links] == [
        ("documentation", "https://docs.kyde.com/start?ref=nav"),
        ("source code", "https://github.com/kyde/kyde"),
    ]


@pytest.mark.parametrize(
    "anchor",
    [
        '<a href="https://other-product.com/docs">Their docs</a>',
        '<a href="javascript:alert(1)">Docs</a>',
        '<a href="#docs">Docs</a>',
        '<a href="https://github.com/features">GitHub docs</a>',
        '<a href="http://[bad/docs">Docs</a>',
        '<a href="https://github.com/openai/tiktoken/blob/main/model.py">Token counts</a>',
        '<a href="/docs/overview.pdf">Docs</a>',
        '<a href="/docs/?q= Free money at https://evil.example">Docs</a>',
        '<a href="/docs/<b>">Docs</a>',
        f'<a href="/docs/{"x" * 300}">Docs</a>',
        '<a href="https://requests.readthedocs.io/">Documentation</a>',
    ],
)
def test_links_that_are_not_the_products_documentation_are_ignored(anchor: str) -> None:
    assert find_help_links(_snapshot(anchor)) == []


def test_a_download_on_github_points_to_the_products_repository() -> None:
    links = find_help_links(
        _snapshot('<a href="https://github.com/someone/kyde-app/releases/latest/download/Setup.exe">Get it</a>')
    )
    assert [x.url for x in links] == ["https://github.com/someone/kyde-app"]


def test_the_front_page_of_the_documentation_comes_first() -> None:
    links = find_help_links(
        _snapshot(
            '<a href="/setup">Getting started</a>', '<a href="/docs/extend/">Extend</a>', '<a href="/docs/">Docs</a>'
        )
    )
    assert links[0].url == "https://kyde.com/docs/"


def test_a_short_brand_needs_an_exact_repository_name() -> None:
    page = _snapshot('<a href="https://github.com/django/django">Built with</a>', url="https://go.dev/")
    assert find_help_links(page) == []


def test_neighbours_on_shared_hosting_are_not_the_same_site() -> None:
    page = _snapshot('<a href="https://other.vercel.app/docs">Docs</a>', url="https://mine.vercel.app/")
    assert find_help_links(page) == []


class DocsPages(FakePages):
    def __init__(self, docs_status: int) -> None:
        super().__init__()
        self.docs_status = docs_status

    def load(self, url: str) -> PageSnapshot:
        page = super().load(url)
        if "/docs" in url:
            return PageSnapshot(url, url, self.docs_status, page.text, page.html)
        return PageSnapshot(url, url, 200, page.text, page.html.replace("</main>", '<a href="/docs">Docs</a></main>'))


def test_description_names_the_product_and_its_documentation(env: Env) -> None:
    video = _queued(env, pages=DocsPages(200))
    caption = env.app().producer.caption_for(video)
    domain = json.loads(video.tools_json)[0]["domain"]
    assert f"🔗 MailMate: https://{domain}/" in caption
    assert f"🔗 MailMate documentation: https://{domain}/docs" in caption


def test_dead_documentation_links_are_left_out(env: Env) -> None:
    video = _queued(env, pages=DocsPages(404))
    assert "documentation" not in env.app().producer.caption_for(video)


# -------------------------------------------------------------- thumbnail


def _publish(env: Env, video: Video) -> None:
    assert video.slot_at is not None
    env.clock.now = video.slot_at + timedelta(minutes=1)
    env.app().publish_due()


def test_every_video_gets_a_thumbnail_in_its_own_words(env: Env) -> None:
    video = _queued(env)
    asset = env.repo.assets(video.id, "thumbnail")[-1]
    assert Path(asset.path).is_file()
    props = env.renderer.stills[-1]
    assert props["thumbnail"]["headline"] == "Answer emails in seconds"
    assert props["thumbnail"]["covers"][0]["src"] == "rec_0/recording.mp4"
    assert props["brand"] == env.config.brand.name


def test_thumbnail_is_set_once_the_upload_is_processed(env: Env) -> None:
    video = _queued(env)
    _publish(env, video)
    assert [(rid, p.name) for rid, p in env.publishers["youtube"].thumbnails] == [("youtube-1", "thumbnail.jpg")]


def test_thumbnail_waits_for_processing(env: Env, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("reels_bot.publishing.PROCESSING_POLLS", 0)
    video = _queued(env)
    env.publishers["youtube"].remote_status = RemoteStatus("processing")
    _publish(env, video)
    assert env.publishers["youtube"].thumbnails == []
    env.publishers["youtube"].remote_status = RemoteStatus("ok")
    env.app().publish_due()
    env.app().publish_due()
    assert len(env.publishers["youtube"].thumbnails) == 1


def test_a_refused_thumbnail_does_not_undo_the_post(env: Env) -> None:
    env.publishers["youtube"].thumbnail_error = PublishError("not allowed", kind="account", status_code=403)
    video = _queued(env)
    _publish(env, video)
    assert env.repo.get_video(video.id).state == VideoState.POSTED.value
    assert not env.app().killswitch.is_paused()


def test_a_dropped_connection_is_not_a_failed_post_and_the_thumbnail_is_tried_again(env: Env) -> None:
    youtube = env.publishers["youtube"]
    youtube.thumbnail_error = TimeoutError("connection dropped")
    video = _queued(env)
    _publish(env, video)
    assert env.repo.get_video(video.id).state == VideoState.POSTED.value
    youtube.thumbnail_error = None
    env.app().publish_due()
    assert len(youtube.thumbnails) == 1 and len(youtube.uploads) == 1


def test_a_thumbnail_that_cannot_be_drawn_does_not_stop_the_video(env: Env) -> None:
    class NoStills(FakeRenderer):
        def still(self, composition: str, props_path: Path, out_path: Path) -> None:
            raise RuntimeError("cannot draw")

    video = _queued(env, renderer=NoStills())
    assert env.repo.assets(video.id, "thumbnail") == []


def test_unsupported_cover_words_are_dropped_without_a_rewrite(env: Env) -> None:
    env.llm.unsupported_text = "Answer emails in seconds"
    video = _queued(env)
    assert json.loads(video.script_json)["thumbnail_text"] == ""
    assert env.llm.calls["script"] == 1
    assert env.renderer.stills[-1]["thumbnail"]["headline"] == json.loads(video.script_json)["hook"]


def test_too_many_cover_words_do_not_cost_a_rewrite() -> None:
    llm = FakeLLM(
        script_queue=[{**make_script("tool_spotlight", 1), "thumbnail_text": "one two three four five six seven"}]
    )
    assert ScriptWriter(llm, "m", []).write([_page()], "tool_spotlight").thumbnail_text == ""


def test_a_closing_too_long_for_the_recording_share_is_caught_before_filming() -> None:
    long = {"name": "MailMate", "summary": "an " + "email " * 13}
    script = Script.model_validate({**make_script("three_tools", 3), "products": [long] * 3})
    assert any("introductions" in p for p in product_problems(script, [_page()] * 3))
    assert product_problems(Script.model_validate(make_script("three_tools", 3)), [_page()] * 3) == []


def test_new_thumbnail_words_only_need_a_new_render(env: Env) -> None:
    video = _queued(env)
    control = VideoControl(env.repo, env.config)
    result = control.save_script(video.id, {"thumbnail_text": "Your inbox, handled"})
    assert result == "render"


# ------------------------------------------------------------------ music


class ListeningMedia(FakeMedia):
    def __init__(self) -> None:
        super().__init__()
        self.levelled: list[tuple[str, float]] = []

    def loudnorm(self, src: Path, dst: Path, target_lufs: float = -16.0) -> None:
        self.levelled.append((src.name, target_lufs))
        super().loudnorm(src, dst, target_lufs)


def test_music_is_brought_to_one_level_before_it_is_mixed(env: Env) -> None:
    media = ListeningMedia()
    video = _queued(env, media=media)
    assert any(name.startswith("track") and level == MUSIC_LUFS for name, level in media.levelled)
    _, props = env.renderer.renders[-1]
    assert props["music"] == "music.wav"
    assert Path(env.repo.assets(video.id, "music")[-1].path).is_file()


def _samples(path: Path) -> np.ndarray:
    with wave.open(str(path)) as f:
        return np.frombuffer(f.readframes(f.getnframes()), dtype=np.int16).astype(float) / 32768


@pytest.fixture(scope="module")
def starter_music(tmp_path_factory: pytest.TempPathFactory) -> Path:
    folder = tmp_path_factory.mktemp("music")
    add_starter_music(folder)
    return folder


def test_starter_tracks_are_different_audible_and_loop_cleanly(starter_music: Path) -> None:
    paths = sorted(starter_music.iterdir())
    assert len(paths) == len({p.read_bytes() for p in paths}) == 6
    for path in paths:
        sound = _samples(path)
        assert 0.3 < np.abs(sound).max() < 1.0
        seconds = sound[: len(sound) // 44100 * 44100].reshape(-1, 44100)
        assert np.sqrt((seconds**2).mean(axis=1)).min() > 0.01  # no silent stretch
        left = sound[::2]
        assert abs(left[0] - left[-1]) < 0.05  # no click where it starts again


def test_starter_tracks_never_replace_the_owners_files(starter_music: Path, tmp_path: Path) -> None:
    folder = tmp_path / "music"
    shutil.copytree(starter_music, folder)
    first = next(folder.iterdir())
    first.write_bytes(b"mine")
    assert add_starter_music(folder) == []
    assert first.read_bytes() == b"mine"


def test_music_chosen_by_an_older_version_is_levelled_too(env: Env) -> None:
    media = ListeningMedia()
    bot = env.app(media=media)
    video = _queued(env, media=media)
    old = env.tmp / "work" / str(video.id) / "music.mp3"
    old.write_bytes(b"loud")
    env.repo.delete_assets(video.id, "music")
    env.repo.add_asset(video.id, "music", old, None, {"track": "loud.mp3"})
    assert bot.producer._music(video, old.parent) == "music.wav"
    assert media.levelled[-1] == ("music.mp3", MUSIC_LUFS)
