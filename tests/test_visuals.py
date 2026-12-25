"""Visual quality: full-resolution frame capture, phrase captions, render settings."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from reels_bot.render.timeline import Layer, Shot, Timeline

# ---------------------------------------------------------------- frame capture


class FakePage:
    """Just enough of a Playwright page: scroll position and screenshots."""

    def __init__(self) -> None:
        self.y = 0
        self.shots = 0
        self.scrolls: list[int] = []

    def evaluate(self, script: str, arg: Any = None) -> Any:
        if arg is not None:
            self.y = int(arg)
            self.scrolls.append(self.y)
        return self.y

    def screenshot(self, **_: Any) -> bytes:
        self.shots += 1
        return b"jpeg-%d" % self.shots


def test_eased_scroll_starts_slowly_and_lands_on_the_target() -> None:
    from reels_bot.record.capture import eased_positions

    ys = eased_positions(100, 1000, 30)
    assert len(ys) == 30 and ys[-1] == 1000 and ys == sorted(ys)
    assert ys[0] - 100 < (1000 - 100) / 30  # eases in, no jump


def test_hold_keeps_time_exact_while_sampling_fewer_screenshots(tmp_path: Path) -> None:
    from reels_bot.record.capture import FPS, HOLD_SAMPLE_EVERY, FrameCapture

    page = FakePage()
    capture = FrameCapture(page, tmp_path)
    capture.hold(1.0)
    assert capture.time_s == pytest.approx(1.0)
    assert page.shots == -(-FPS // HOLD_SAMPLE_EVERY)  # one fresh frame every few, the rest repeat it
    assert sum(d for _, d in capture.entries()) == pytest.approx(1.0)


def test_scroll_takes_one_screenshot_per_frame_and_ends_on_target(tmp_path: Path) -> None:
    from reels_bot.record.capture import FPS, FrameCapture

    page = FakePage()
    capture = FrameCapture(page, tmp_path)
    capture.scroll_to(600, 1.0)
    assert page.shots == FPS and page.scrolls[-1] == 600
    assert capture.time_s == pytest.approx(1.0)
    assert all(p.is_file() for p, _ in capture.entries())


def test_scroll_to_the_same_place_just_holds(tmp_path: Path) -> None:
    from reels_bot.record.capture import FPS, FrameCapture

    page = FakePage()
    capture = FrameCapture(page, tmp_path)
    capture.scroll_to(0, 1.0)
    assert page.shots < FPS and capture.time_s == pytest.approx(1.0)


def test_recording_context_records_no_low_res_video(tmp_path: Path) -> None:
    from reels_bot.record.recorder import VIEWPORT, recording_context_options

    options = recording_context_options()
    assert "record_video_dir" not in options  # an active recorder would override the capture settings
    assert options["viewport"] == VIEWPORT and options["device_scale_factor"] == 2
    assert VIEWPORT["width"] * 2 == 1080 and VIEWPORT["height"] * 2 == 1920  # screenshots are full 1080x1920
    assert options["bypass_csp"] is True


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")
def test_frames_become_a_30fps_1080x1920_video_with_the_right_length(tmp_path: Path) -> None:
    from reels_bot.media import FFmpeg

    frames = []
    for i, colour in enumerate(("red", "blue")):
        path = tmp_path / f"{i}.jpg"
        subprocess.run(
            ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color={colour}:s=1080x1920", "-frames:v", "1", str(path)],
            check=True,
        )
        frames.append(path)
    media = FFmpeg()
    out = tmp_path / "out.mp4"
    media.frames_to_video([(frames[0], 0.5), (frames[1], 1.0)], out)
    info = media.probe(out)
    assert (info.width, info.height) == (1080, 1920) and info.fps == pytest.approx(30, abs=0.1)
    assert info.duration_s == pytest.approx(1.5, abs=0.1)


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            pw.chromium.launch().close()
        return True
    except Exception:
        return False


FOOTER_PAGE = """<!doctype html><html><head><style>h2,p{margin:0}</style></head><body style="margin:0">
<main><section style="height:2400px"><h2 id="hero">Try it free</h2><p>Main content</p></section></main>
<footer style="height:900px"><a id="foot">Try it free</a><p>Legal notice</p></footer>
</body></html>"""


@pytest.mark.skipif(not _chromium_available(), reason="needs Playwright Chromium")
def test_targets_prefer_page_content_and_scrolling_stops_above_the_footer(tmp_path: Path) -> None:
    from playwright.sync_api import sync_playwright

    from reels_bot.record.recorder import CONTENT_LIMIT_JS, FIND_TEXT_JS, VIEWPORT

    page_file = tmp_path / "page.html"
    page_file.write_text(FOOTER_PAGE, encoding="utf-8")
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport=VIEWPORT)
        page.goto(page_file.as_uri())
        assert page.evaluate(FIND_TEXT_JS, "Try it free")
        picked = page.locator("[data-reels-bot-target='1']").first.get_attribute("id")
        limit = page.evaluate(CONTENT_LIMIT_JS)
        browser.close()
    assert picked == "hero"  # the same words in the footer are ignored
    assert limit == 2400 - VIEWPORT["height"]  # the last screen ends where the footer starts


# ---------------------------------------------------------------- captions


def _words(text: str, start: float = 0.0, step: float = 0.4) -> list[dict[str, Any]]:
    return [
        {"text": w, "start": round(start + i * step, 3), "end": round(start + i * step + 0.35, 3)}
        for i, w in enumerate(text.split())
    ]


def _texts(groups: list[dict[str, Any]]) -> list[str]:
    return [" ".join(w["text"] for w in g["words"]) for g in groups]


def test_captions_never_join_two_sentences_and_stay_short() -> None:
    from reels_bot.render.captions import MAX_GROUP_WORDS, caption_groups

    groups = caption_groups(
        _words("Stop missing what is said. GDPR compliant. Follow for a new AI tool every day."), []
    )
    texts = _texts(groups)
    assert "GDPR compliant." in texts
    assert all(len(g["words"]) <= MAX_GROUP_WORDS for g in groups)
    for g in groups:  # punctuation only ever ends a group
        assert not any(w["text"][-1] in ".!?," for w in g["words"][:-1])


def test_long_words_get_their_own_group() -> None:
    from reels_bot.render.captions import MAX_GROUP_CHARS, caption_groups

    groups = caption_groups(_words("Automatic transcription everywhere now"), [])
    assert all(len(" ".join(w["text"] for w in g["words"])) <= MAX_GROUP_CHARS or len(g["words"]) == 1 for g in groups)


def test_a_pause_in_speech_starts_a_new_group() -> None:
    from reels_bot.render.captions import caption_groups

    words = _words("first part") + _words("after pause", start=3.0)
    assert _texts(caption_groups(words, [])) == ["first part", "after pause"]


def test_groups_stay_up_until_the_next_one_but_not_through_long_silences() -> None:
    from reels_bot.render.captions import MAX_LINGER_S, caption_groups

    words = _words("one two three four") + _words("later words", start=5.0)
    groups = caption_groups(words, [])
    assert groups[0]["end"] == groups[1]["start"]  # no flicker between groups
    assert groups[1]["end"] - groups[1]["words"][-1]["end"] <= MAX_LINGER_S + 1e-9
    assert groups[-1]["end"] <= groups[-1]["words"][-1]["end"] + MAX_LINGER_S + 1e-9


def test_captions_are_hidden_while_big_text_is_on_screen() -> None:
    from reels_bot.render.captions import caption_groups

    words = _words("this hook is on screen") + _words("then the points", start=4.0)
    groups = caption_groups(words, quiet=[(0.0, 3.5)])
    assert _texts(groups) == ["then the points"]


def test_props_hide_captions_under_hook_and_cta_text() -> None:
    from reels_bot.interfaces import Word
    from reels_bot.render.remotion import build_props

    timeline = Timeline(
        12.0,
        [
            Shot("recording", 0, 3, [Layer("r.mp4", 0)], text="Hook text"),
            Shot("recording", 3, 9, [Layer("r.mp4", 3)], text="Point", point_index=0, zoom=True),
            Shot("broll", 9, 12, [Layer("b.mp4", 0)], text="Follow for more"),
        ],
    )
    words = [Word(w["text"], w["start"], w["end"]) for w in _words("hook words here") + _words("point words", 4.0)]
    words += [Word("follow", 9.5, 9.9)]
    props = build_props("tool_spotlight", timeline, words, "voice.wav", None, [])
    assert _texts(props["captions"]) == ["point words"]


# ---------------------------------------------------------------- render settings


def test_remotion_renders_with_high_quality_encoder_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from reels_bot.render import remotion

    seen: list[list[str]] = []

    def fake_run(args: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        seen.append(args)
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(remotion.shutil, "which", lambda _: "npx")
    monkeypatch.setattr(remotion.subprocess, "run", fake_run)
    props = tmp_path / "props.json"
    props.write_text("{}", encoding="utf-8")
    remotion.RemotionRenderer(tmp_path).render("ToolSpotlight", props, tmp_path / "out.mp4")
    assert "--crf=17" in seen[0] and "--x264-preset=slow" in seen[0]
