"""The bot finds a tool that works without an account, tries it with sample input, and films itself using it."""

from __future__ import annotations

import http.server
import json
import shutil
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from reels_bot.db.models import VideoState
from reels_bot.interfaces import PageSnapshot, RecordingResult, Stop, ToolNotShown, ToolTrial
from reels_bot.media import FFmpeg
from reels_bot.record.recorder import PlaywrightRecorder
from reels_bot.record.tool_finder import PlaywrightToolFinder, tool_links
from reels_bot.script.writer import Script, ScriptWriter, ToolPage
from tests.conftest import Env
from tests.fakes import FakeLLM, make_script

HIGHEST_BLOCKED_PORT = 10080  # Chromium refuses to open some ports up to this one
WORDS = "<p>Plan your income with clear numbers that never leave your own browser at all.</p>" * 6
TALL = "<div style='height:1500px'></div>"
CLOCK = "<p id=clock>0</p><script>setInterval(()=>clock.textContent=Date.now(),100)</script>"
CALCULATOR = (
    "<label for=v>Monthly views</label><br><input id=v type=number value=500 style='width:200px;height:40px'>"
    "<div style='height:300px'></div><div><span>Yearly income</span> <b id=out style='font-size:30px'>$60</b></div>"
    "<script>v.oninput=()=>{out.textContent='$'+v.value*12/100;"
    "if(v.value>=1000)document.body.style.background='rgb(0,0,220)'}</script>"
)
SERVER_ONLY = (
    "<label for=t>Your text</label><textarea id=t style='width:300px;height:80px'></textarea>"
    "<button onclick=\"fetch('/generate',{method:'POST'}).then(()=>r.textContent='Done with 12 words')"
    ".catch(()=>r.textContent='Network error, please try again')\">Generate</button><p id=r></p>"
)
PRIVATE = (
    '<form action=/join><label for=e>Phone number</label><input id=e type=number oninput="x.textContent=this.value*2">'
    '<label for=m>Age</label><input id=m type=number oninput="x.textContent=this.value*3"><input type=email></form>'
    "<p id=x>Total 0 points</p>"
)
LINKS = "<a href=/signup>Try it free</a><a href=/blog/tools>Tool news</a><a href=/calculator>Open calculator</a>"


class Site(http.server.ThreadingHTTPServer):
    pages: dict[str, str]
    asked: list[str]


class Handler(http.server.BaseHTTPRequestHandler):
    server: Site

    def _answer(self) -> None:
        self.server.asked.append(f"{self.command} {self.path}")
        body = self.server.pages.get(self.path, "")
        self.send_response(200 if body else 404)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write(f"<!doctype html><title>T</title><body><h1>Money tools</h1>{WORDS}{body}{TALL}".encode())

    do_GET = do_POST = _answer

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def site() -> Iterator[Site]:
    server = Site(("127.0.0.1", 0), Handler)
    while server.server_port <= HIGHEST_BLOCKED_PORT:
        server.server_close()
        server = Site(("127.0.0.1", 0), Handler)
    server.asked, server.pages = [], {}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def _url(site: Site, path: str = "/") -> str:
    return f"http://127.0.0.1:{site.server_port}{path}"


def _find(site: Site, home: str) -> ToolTrial | None:
    sync_api = pytest.importorskip("playwright.sync_api")
    site.pages["/"] = home
    try:
        return PlaywrightToolFinder().find(PageSnapshot(_url(site), _url(site), 200, "", home))
    except sync_api.Error as exc:
        if "Executable doesn't exist" in str(exc):
            pytest.skip("Chromium is not installed")
        raise


def test_links_to_accounts_and_articles_are_not_tools() -> None:
    html = LINKS + "<a href=/about>About</a><a href=https://other.example/tool>Tool</a><a href=/app.zip>App tool</a>"
    page = PageSnapshot("https://money.example/", "https://money.example/", 200, "", html)
    assert tool_links(page) == ["https://money.example/calculator"]


def test_a_calculator_behind_a_link_is_found_and_really_tried(site: Site) -> None:
    site.pages["/calculator"] = CLOCK + CALCULATOR
    trial = _find(site, LINKS + CLOCK)
    assert trial is not None
    assert (trial.url, trial.label, trial.value) == (_url(site, "/calculator"), "Monthly views", "1000")
    assert trial.results == ["Yearly income $120"], "what the page really showed, without the ticking clock"
    assert "GET /signup" not in site.asked


def test_a_tool_on_the_homepage_itself_is_found(site: Site) -> None:
    trial = _find(site, CALCULATOR)
    assert trial is not None and trial.url == _url(site)


def test_a_text_tool_is_not_mistaken_for_a_secret_token(site: Site) -> None:
    counter = (
        "<label for=token-input>Your text</label><textarea id=token-input style='width:300px;height:80px' "
        "oninput=\"n.textContent=this.value.split(' ').length+' tokens counted'\"></textarea><p id=n></p>"
    )
    trial = _find(site, counter)
    assert trial is not None and trial.results == ["10 tokens counted"]
    assert _find(site, counter.replace("Your text", "Access token")) is None


def test_the_plain_address_is_kept_and_a_jump_to_another_site_is_refused(site: Site) -> None:
    renames = "<script>addEventListener('load',()=>history.replaceState(0,'','?views=500'))</script>"
    site.pages["/calculator"] = CALCULATOR + renames
    trial = _find(site, LINKS)
    assert trial is not None and trial.url == _url(site, "/calculator")
    site.pages["/calculator"] = f"<script>location='http://localhost:{site.server_port}/other'</script>"
    site.pages["/other"] = CALCULATOR
    assert _find(site, LINKS) is None


def test_a_tool_that_needs_the_server_or_personal_data_is_not_used(site: Site) -> None:
    site.pages["/calculator"] = SERVER_ONLY
    assert _find(site, LINKS + PRIVATE) is None
    assert not [r for r in site.asked if r.startswith("POST") or "join" in r]


def test_the_tool_is_used_on_camera_and_the_homepage_comes_back(site: Site, tmp_path: Path) -> None:
    pytest.importorskip("playwright.sync_api")
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is not installed")
    from tests.test_actions import _pixel

    site.pages = {"/": "<h2>Plan ahead</h2>" + TALL + "<h2>Share it</h2>", "/calculator": CALCULATOR}
    trial = ToolTrial(_url(site, "/calculator"), "Monthly views", "1000", "", ["Yearly income $120"])
    stops = [Stop("Plan ahead", "Type 1000 views to see 120 dollars.", 8.0, trial), Stop("Share it", "Send it.", 3.0)]
    result = PlaywrightRecorder(FFmpeg()).record(_url(site), stops, tmp_path, 2.0)
    assert result.actions[:2] == ["type", "result"]
    used, after = result.points
    assert used.found and used.end_s - used.start_s == pytest.approx(8.0, abs=0.3)
    shown = next(e for e in result.events if e.kind == "result")
    assert shown.start_s < used.start_s + 5.6, "early enough to be seen when the voice is quicker than planned"
    red, _, blue = _pixel(result.path, used.end_s - 0.3, 1060, 1900)
    assert blue > 150 and red < 80, "the calculator has the new number"
    red, _, _ = _pixel(result.path, after.end_s - 0.3, 1060, 1900)
    assert red > 200, "the homepage again"
    assert after.found


def test_the_other_results_are_pointed_at_too(site: Site, tmp_path: Path) -> None:
    pytest.importorskip("playwright.sync_api")
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is not installed")
    more = "".join(f"<p id=r{i}>Result {i}: 0</p>" for i in range(3))
    fill = (
        "<script>v.addEventListener('input',()=>{for(const i of [0,1,2])"
        "window['r'+i].textContent=`Result ${i}: ${v.value*(i+2)}`})</script>"
    )
    site.pages = {"/": "<h2>Plan ahead</h2>", "/calculator": CALCULATOR + more + fill}
    shown_after = ["Yearly income $120", "Result 0: 2000", "Result 1: 3000", "Result 2: 4000"]
    trial = ToolTrial(_url(site, "/calculator"), "Monthly views", "1000", "", shown_after)
    result = PlaywrightRecorder(FFmpeg()).record(_url(site), [Stop("Plan ahead", "x", 9.0, trial)], tmp_path, 1.0)
    shown = [round(e.end_s - e.start_s, 2) for e in result.events if e.kind == "result"]
    assert len(shown) >= 2
    assert shown[0] >= 2.0 and min(shown) >= 1.2, "long enough to read, the main one longest"
    assert result.points[0].end_s == pytest.approx(10.0, abs=0.3)


INCOME = ["Yearly income $120"]
COUNTS_ON_LEAVING = CALCULATOR.replace("v.oninput", "v.onchange")
OTHER_RESULT = CALCULATOR.replace("/100", "/50")
COVERED = CALCULATOR + "<div style='position:absolute;inset:0;z-index:9'></div>"


def _film_tool(site: Site, out: Path, seconds: float = 8.0) -> RecordingResult:
    pytest.importorskip("playwright.sync_api")
    if shutil.which("ffmpeg") is None:
        pytest.skip("ffmpeg is not installed")
    trial = ToolTrial(_url(site, "/calculator"), "Monthly views", "1000", "", INCOME)
    return PlaywrightRecorder(FFmpeg()).record(_url(site), [Stop("Plan ahead", "x", seconds, trial)], out, 1.0)


@pytest.mark.parametrize("page", ["<p>Moved</p>", OTHER_RESULT, COVERED, "jump"])
def test_a_result_that_cannot_be_shown_is_reported(site: Site, tmp_path: Path, page: str) -> None:
    jump = f"<script>location='http://localhost:{site.server_port}/other'</script>"
    site.pages = {"/": "<h2>Plan ahead</h2>", "/calculator": jump if page == "jump" else page, "/other": CALCULATOR}
    with pytest.raises(ToolNotShown):
        _film_tool(site, tmp_path)


def test_a_tool_that_counts_when_the_field_is_left_is_filmed(site: Site, tmp_path: Path) -> None:
    site.pages = {"/": "<h2>Plan ahead</h2>", "/calculator": CLOCK + COUNTS_ON_LEAVING}
    assert "result" in _film_tool(site, tmp_path).actions


def test_what_is_typed_never_leaves_the_computer(site: Site) -> None:
    leaks = (
        CALCULATOR
        + "<script>v.addEventListener('input',()=>{fetch('/leak?v='+v.value);new Image().src='/i?v='+v.value})</script>"
    )
    assert _find(site, leaks) is not None
    assert not [r for r in site.asked if "?v=" in r]


@pytest.mark.parametrize(
    "message", ["The model couldn't download. Check your connection.", "Unable to load 3 files", "You are offline now"]
)
def test_an_error_message_is_not_a_result(site: Site, message: str) -> None:
    assert _find(site, CALCULATOR + f'<p id=m></p><script>v.oninput=()=>m.textContent="{message}"</script>') is None


def test_account_numbers_and_doubled_labels_are_left_alone(site: Site) -> None:
    for label in ("Account number", "Routing number", "PIN", "Tax ID", "Passport number", "Age"):
        assert _find(site, CALCULATOR.replace("Monthly views", label)) is None, label
    twin = "<label for=w>Monthly views</label><input id=w type=number style='width:200px;height:40px'>"
    assert _find(site, twin + CALCULATOR) is None


def test_each_field_is_tried_on_a_fresh_page(site: Site) -> None:
    first = "<label for=w>Extra</label><input id=w type=number value=1 style='width:200px;height:40px'>"
    adds = "<script>v.oninput=()=>out.textContent='$'+(v.value*1+w.value*1)</script>"
    trial = _find(site, first + CALCULATOR + adds)
    assert trial is not None and (trial.label, trial.results) == ("Monthly views", ["Yearly income $1001"])


TRIAL = ToolTrial("https://m.example/calc", "Monthly views", "1000", "", ["Yearly income $120"])


def _page(trial: ToolTrial | None) -> ToolPage:
    text = "Write emails faster Summarize long documents Works with your calendar MailMate"
    return ToolPage(1, "MailMate", "https://m.example", "m.example", text, trial)


def test_the_script_must_use_the_tool_in_exactly_one_point() -> None:
    llm = FakeLLM()
    unused, used = make_script("tool_spotlight", 1), make_script("tool_spotlight", 1)
    used["points"][1]["uses_tool"] = True
    llm.script_queue = [unused, used]
    script = ScriptWriter(llm, "m", []).write([_page(TRIAL)], "tool_spotlight")
    assert [p.uses_tool for p in script.points] == [False, True, False]
    assert "Yearly income $120" in llm.prompts[0] and "Monthly views" in llm.prompts[0]
    assert "uses_tool" in llm.prompts[1].split("previous answer was invalid")[1]


def test_a_writer_that_never_marks_the_tool_still_gets_a_script() -> None:
    llm = FakeLLM()
    llm.script_queue = [make_script("tool_spotlight", 1) for _ in range(3)]
    script = ScriptWriter(llm, "m", []).write([_page(TRIAL)], "tool_spotlight")
    assert not any(p.uses_tool for p in script.points)


def test_the_point_about_the_tool_is_long_enough_to_show_the_result() -> None:
    llm = FakeLLM()
    short, good = make_script("tool_spotlight", 1, filler=" " + "really " * 8), make_script("tool_spotlight", 1)
    short["points"][0] |= {"uses_tool": True, "narration": "Type a number and see your income."}
    good["points"][0]["uses_tool"] = True
    llm.script_queue = [short, good]
    ScriptWriter(llm, "m", []).write([_page(TRIAL)], "tool_spotlight")
    assert "at least 16 words" in llm.prompts[1]


def test_results_survive_a_long_homepage_in_the_fact_check() -> None:
    page = ToolPage(1, "M", "https://m.example", "m.example", "word " * 1600, TRIAL)
    assert "Yearly income $120" in page.facts()[:8000]


def test_without_a_tool_no_point_claims_to_use_one() -> None:
    llm = FakeLLM()
    raw = make_script("tool_spotlight", 1)
    raw["points"][0]["uses_tool"] = True
    llm.script_queue = [raw]
    script = ScriptWriter(llm, "m", []).write([_page(None)], "tool_spotlight")
    assert not any(p.uses_tool for p in script.points)
    assert Script.model_validate(make_script("tool_spotlight", 1)).points[0].uses_tool is False


class Finder:
    def __init__(self, answer: ToolTrial | Exception | None) -> None:
        self.answer = answer

    def find(self, page: PageSnapshot) -> ToolTrial | None:
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def test_the_found_tool_reaches_the_fact_check_and_the_camera(env: Env) -> None:
    raw = make_script("tool_spotlight", 1)
    raw["points"][2]["uses_tool"] = True
    env.llm.script_queue = [raw]
    video = env.app(tools=Finder(TRIAL)).produce(count=1)[0]
    assert video.state == VideoState.QUEUED.value
    check = next(p for p in env.llm.prompts if p.startswith("Check each narration sentence"))
    assert "Yearly income $120" in check
    assert [s.trial for s in env.recorder.stops] == [None, None, TRIAL]
    assert json.loads(video.tools_json)[0]["trial"]["value"] == "1000"


def test_a_tool_that_cannot_be_filmed_gets_a_script_without_it(env: Env) -> None:
    first = make_script("tool_spotlight", 1)
    first["points"][0]["uses_tool"] = True
    env.llm.script_queue = [first, make_script("tool_spotlight", 1)]
    env.recorder.tool_error = ToolNotShown("another result")
    video = env.app(tools=Finder(TRIAL)).produce(count=1)[0]
    assert video.state == VideoState.QUEUED.value
    assert json.loads(video.tools_json)[0]["trial"] is None
    assert [s.trial for s in env.recorder.stops] == [None] * 3
    assert "Yearly income" not in env.llm.prompts[-1]


def test_a_failing_search_for_a_tool_does_not_stop_the_video(env: Env) -> None:
    video = env.app(tools=Finder(RuntimeError("browser died"))).produce(count=1)[0]
    assert video.state == VideoState.QUEUED.value
