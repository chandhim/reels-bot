"""Good videos must not be turned down by mistake, and weak ones must stop before they cost a whole run."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from reels_bot.db.models import VideoState
from reels_bot.interfaces import Action, Focus, PageSnapshot, PointTiming, ToolTrial
from reels_bot.qa.factcheck import check_facts
from reels_bot.render.timeline import RecordingInfo, build_timeline
from reels_bot.script.writer import Script, ToolPage, product_problems
from reels_bot.voice.tts import SegmentTiming
from tests.conftest import Env
from tests.fakes import FakeLLM, FakePages, FakeSource, candidates, make_script

TRIAL = ToolTrial("https://tool2.example/", "Monthly income", "100", "", ["Yearly income $1,200"])


class OneUsableSite:
    """Only one of the sites has a tool that works on camera."""

    def __init__(self, part: str) -> None:
        self.part = part
        self.asked: list[str] = []

    def find(self, page: PageSnapshot) -> ToolTrial | None:
        self.asked.append(page.url)
        return TRIAL if self.part in page.url else None


def test_the_fact_checker_sees_every_tools_page() -> None:
    llm = FakeLLM()
    pages = "\n\n".join("x" * 7900 + f" fact {i}" for i in range(3))
    check_facts(llm, "m", pages, ["Fact 2 is true."])
    assert "fact 2" in llm.prompts[-1], "claims about the last tool were called unsupported when its page was cut off"


@pytest.mark.parametrize(
    ("listed", "title", "product", "allowed"),
    [
        ("Shredproof", "", "Shredproof", True),  # a short listing name is the product's own name
        ("A shredder simulator with no AI at all", "Shredproof - test your shredder", "Shredproof", True),
        ("A shredder simulator with no AI at all", "", "Shredder Simulator", False),
        ("Shredproof", "", "Papercut", False),
    ],
)
def test_a_product_name_may_come_from_the_title_or_a_short_listing(
    listed: str, title: str, product: str, allowed: bool
) -> None:
    data = make_script("tool_spotlight", 1)
    data["products"] = [{"name": product, "summary": "a page that tests how well a shredder works"}]
    page = ToolPage(1, listed, "https://x.github.io", "x.github.io", "Would your shredder stop it?", None, title)
    assert (product_problems(Script.model_validate(data), [page]) == []) is allowed


def test_the_title_is_a_fact_the_script_may_use() -> None:
    page = ToolPage(1, "x", "https://x.io", "x.io", "Body text", None, "Shredproof")
    assert "Shredproof" in page.facts() and "Body text" in page.facts()


def test_the_idea_whose_tool_works_is_filmed_first(env: Env) -> None:
    env.sources = [FakeSource("hackernews", candidates(4))]
    urls = [c.url for c in candidates(4)]
    finder = OneUsableSite(urls[2])
    bot = env.app(tools=finder)
    video = bot.produce(count=1)[0]
    assert env.repo.get_idea(video.idea_id).url == urls[2]
    assert len(finder.asked) == len(set(finder.asked)), "a site already looked at is not searched again"


def test_without_a_usable_tool_the_best_idea_is_still_made(env: Env) -> None:
    env.sources = [FakeSource("hackernews", candidates(3))]
    videos = env.app(tools=OneUsableSite("nowhere")).produce(count=1)
    assert videos[0].state == VideoState.QUEUED.value


def test_a_page_with_a_demo_video_comes_before_plain_pages(env: Env) -> None:
    env.sources = [FakeSource("hackernews", candidates(4))]
    urls = [c.url for c in candidates(4)]

    class OneDemo(FakePages):
        def load(self, url: str) -> PageSnapshot:
            page = super().load(url)
            return replace(page, html=page.html + "<video src='demo.mp4'></video>") if url == urls[2] else page

    video = env.app(tools=OneUsableSite("nowhere"), pages=OneDemo()).produce(count=1)[0]
    assert env.repo.get_idea(video.idea_id).url == urls[2]


def test_weak_footage_is_not_filmed_a_second_time(env: Env) -> None:
    scores: dict[str, Any] = {"hook": 7, "clarity": 8, "usefulness": 7, "visual": 3, "reasons": {"visual": "static"}}
    env.llm.judge_queue = [scores]
    env.sources = [FakeSource("hackernews", candidates(3))]
    first, second = env.app().produce(count=1)[:2]
    assert first.state == VideoState.REJECTED.value and "score gate" in (first.reject_reason or "")
    assert len(env.repo.gate_scores(first.id)) == 1
    assert second.state == VideoState.QUEUED.value, "the next idea gets its turn"


def _layer_of(shot: int, events: list[Action]) -> Any:
    segments = [SegmentTiming(i, "point", "x", s, s + 5.0) for i, s in enumerate([0.0, 5.0, 10.0, 15.0, 20.0])]
    points = [PointTiming(i, 4.0 + 8 * i, 12.0 + 8 * i, True) for i in range(3)]
    rec = RecordingInfo("rec_0/recording.mp4", 30, points, focus=[Focus(8.4, 0.5, 0.2, 1.3)], events=events)
    return (
        build_timeline("tool_spotlight", segments, ["a", "b", "c"], [0, 0, 0], [rec], [], "h", "c")
        .shots[shot]
        .layers[0]
    )


def test_the_video_opens_on_the_result_when_there_is_one() -> None:
    layer = _layer_of(0, [Action("type", 5.0, 6.0), Action("result", 9.0, 12.0)])
    assert layer.src_from == 8.4, "from the moment the camera goes in"
    assert layer.focus[0].at_s == 0.0
    assert layer.src_from + 5.1 * layer.playback_rate <= 12.0 + 0.01, "never runs into the next section"


def test_the_video_opens_on_the_page_without_a_result() -> None:
    assert _layer_of(0, [Action("point", 9.0, 12.0)]).src_from == 0.0
    assert _layer_of(0, [Action("result", 11.5, 12.0)]).src_from == 0.0, "too short to fill the opening"


def test_the_ending_repeats_the_best_moment_and_does_not_freeze() -> None:
    tapped = _layer_of(-1, [Action("tap", 5.0, 9.0), Action("point", 13.0, 16.0)])
    assert tapped.src_from == 5.0
    quiet = _layer_of(-1, [])
    assert quiet.src_from == 4.0, "a whole section, not the few seconds at the top of the page"
