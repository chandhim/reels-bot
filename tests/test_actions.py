"""What the recorder does on a page: it operates harmless controls and plays the product's own demo."""

from __future__ import annotations

import base64
import hashlib
import http.server
import shutil
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from reels_bot.interfaces import RecordingResult, Stop
from reels_bot.media import FFmpeg
from reels_bot.record.camera import FPS, SCROLL_MIN_S, SLOW_PHOTO_S, PageCamera
from reels_bot.record.recorder import PlaywrightRecorder

HIGHEST_BLOCKED_PORT = 10080  # Chromium refuses to open some ports up to this one
SOCKET_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"  # fixed by RFC 6455
FILLER = "<p>It drafts a clear reply from a few short notes for busy people every day.</p>" * 6
STOP = Stop("Pick a style", "Choose the friendly tone and see the reply change.", 6.0)

LONG_STOP = Stop(STOP.target, STOP.narration, 10.0)

TABS = (
    "<h2>Pick a style</h2><div role=tablist>"
    "<button role=tab aria-selected=true>Formal</button>"
    "<button role=tab aria-selected=false onclick=\"document.body.style.background='rgb(0,0,220)';"
    "fetch('/spend',{method:'POST'})\">Friendly</button></div><div style='height:1500px'></div>"
)
RISKY = (
    "<h2>Pick a style</h2>"
    "<button aria-expanded=false onclick=\"fetch('/delete')\">Delete account</button>"
    "<button aria-expanded=false onclick=\"fetch('/signup')\">Sign up free</button>"
    "<form><button aria-expanded=false type=button onclick=\"fetch('/form')\">More</button></form>"
    "<a href='/away' role=tab>Friendly</a><div style='height:1500px'></div>"
)
LEAVES = (
    "<h2>Pick a style</h2><button role=tab aria-selected=false onclick=\"location.href='/away'\">Friendly</button>"
    "<div style='height:1500px'></div>"
)
PLAIN = (
    "<h2>Pick a style</h2><ul><li>Formal replies for work</li><li>A friendly tone for customers</li>"
    "<li>Short answers</li></ul><div style='height:1500px'></div>"
)


class Site(http.server.ThreadingHTTPServer):
    body = ""
    asked: list[str]
    socket_opened: threading.Event
    socket_got: threading.Event


class Handler(http.server.BaseHTTPRequestHandler):
    server: Site

    def _answer(self) -> None:
        self.server.asked.append(f"{self.command} {self.path}")
        page = f"<!doctype html><title>Tool</title><body style='margin:20px'><h1>Write emails faster</h1>{FILLER}"
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.end_headers()
        self.wfile.write((page + self.server.body).encode())

    do_POST = _answer

    def do_GET(self) -> None:
        if self.path != "/socket":
            self._answer()
            return
        digest = hashlib.sha1((self.headers["Sec-WebSocket-Key"] + SOCKET_GUID).encode()).digest()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", base64.b64encode(digest).decode())
        self.end_headers()
        self.server.socket_opened.set()
        first = self.rfile.read(1)
        if first and first[0] & 0x0F in (1, 2):  # a text or binary message, not a goodbye
            self.server.socket_got.set()

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def site() -> Iterator[Site]:
    server = Site(("127.0.0.1", 0), Handler)
    while server.server_port <= HIGHEST_BLOCKED_PORT:
        server.server_close()
        server = Site(("127.0.0.1", 0), Handler)
    server.asked = []
    server.socket_opened, server.socket_got = threading.Event(), threading.Event()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def _film(site: Site, body: str, out: Path, *stops: Stop, intro_s: float = 2.0) -> RecordingResult:
    sync_api = pytest.importorskip("playwright.sync_api")
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        pytest.skip("ffmpeg is not installed")
    site.body = body
    try:
        return PlaywrightRecorder(FFmpeg()).record(
            f"http://127.0.0.1:{site.server_port}/", list(stops) or [STOP], out, intro_s
        )
    except sync_api.Error as exc:
        if "Executable doesn't exist" in str(exc):
            pytest.skip("Chromium is not installed")
        raise


def _pixel(video: Path, at: float, x: int, y: int) -> tuple[int, int, int]:
    args = [str(shutil.which("ffmpeg")), "-v", "error", "-ss", str(at), "-i", str(video), "-frames:v", "1"]
    args += ["-vf", f"crop=2:2:{x}:{y}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    red, green, blue = subprocess.run(args, capture_output=True, check=True).stdout[:3]
    return red, green, blue


def test_a_tab_is_opened_on_camera_without_sending_anything(site: Site, tmp_path: Path) -> None:
    result = _film(site, TABS, tmp_path)
    assert "tap" in result.actions
    red, _, blue = _pixel(result.path, result.points[0].end_s - 0.2, 1060, 1900)
    assert blue > 150 and red < 80, "the page shows the opened tab"
    assert "POST /spend" not in site.asked
    assert result.points[0].end_s - result.points[0].start_s == pytest.approx(STOP.hold_s, abs=0.3)


def test_risky_controls_are_left_alone(site: Site, tmp_path: Path) -> None:
    result = _film(site, RISKY, tmp_path)
    assert "tap" not in result.actions
    assert not {"GET /delete", "GET /signup", "GET /form", "GET /away"} & set(site.asked)


def test_a_control_that_leaves_the_page_is_stopped(site: Site, tmp_path: Path) -> None:
    result = _film(site, LEAVES.replace("<h2>", "<style>body{background:rgb(220,0,0)}</style><h2>"), tmp_path)
    assert "tap" in result.actions
    assert "GET /away" not in site.asked
    red, _, blue = _pixel(result.path, result.points[0].end_s - 0.2, 1060, 1900)
    assert red > 150 and blue < 80, "the page itself is still shown, not an error page"


def test_a_page_opening_another_window_does_not_stop_the_filming(site: Site, tmp_path: Path) -> None:
    opens = "const a=document.createElement('a');a.href='/away';a.target='_blank';document.body.append(a);a.click()"
    result = _film(site, LEAVES.replace("location.href='/away'", opens), tmp_path)
    assert "tap" in result.actions and "GET /away" not in site.asked
    assert result.points[0].end_s - result.points[0].start_s == pytest.approx(STOP.hold_s, abs=0.3)


def test_nothing_is_sent_over_an_open_socket(site: Site, tmp_path: Path) -> None:
    sent = "window.sent=1;s.send('spend')"
    page = LEAVES.replace("location.href='/away'", sent)
    page = "<script>const s=new WebSocket(`ws://${location.host}/socket`)</script>" + page
    result = _film(site, page, tmp_path)
    assert "tap" in result.actions
    assert site.socket_opened.is_set(), "the page had its connection"
    assert not site.socket_got.wait(0.5)


def test_an_item_that_disappears_does_not_lose_the_recording(site: Site, tmp_path: Path) -> None:
    script = "<script>document.addEventListener('mousemove',()=>document.querySelector('ul')?.remove())</script>"
    started = time.monotonic()
    result = _film(site, PLAIN + script, tmp_path)
    assert result.points[0].end_s - result.points[0].start_s == pytest.approx(STOP.hold_s, abs=0.3)
    assert time.monotonic() - started < 28, "it did not wait for the missing item"


def test_an_action_error_leaves_a_plain_recording(site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("reels_bot.record.actions.FIND_CONTROLS_JS", "() => { throw new Error('site broke this') }")
    result = _film(site, TABS, tmp_path)
    assert result.actions == []
    assert result.points[0].end_s - result.points[0].start_s == pytest.approx(STOP.hold_s, abs=0.3)


def test_a_short_stop_is_not_stretched_by_a_far_control(site: Site, tmp_path: Path) -> None:
    far = TABS.replace("<div role=tablist>", "<div style='height:700px'></div><div role=tablist>")
    result = _film(site, far, tmp_path, Stop("Pick a style", "Choose the friendly tone.", 4.9))
    assert result.points[0].end_s - result.points[0].start_s == pytest.approx(4.9, abs=0.1)


def test_the_next_section_is_found_after_a_tab_was_opened(site: Site, tmp_path: Path) -> None:
    show = "for(const p of document.querySelectorAll('section'))p.hidden=p.id!='{0}';"
    show += "for(const t of document.querySelectorAll('[role=tab]'))t.setAttribute('aria-selected',t.id=='t{0}')"
    body = (
        "<h2>Pick a style</h2><div role=tablist>"
        f'<button role=tab id=ta aria-selected=true onclick="{show.format("a")}">Formal</button>'
        f'<button role=tab id=tb aria-selected=false onclick="{show.format("b")}">Friendly</button></div>'
        "<section id=a><h3>Works with your calendar</h3></section><section id=b hidden>Hello</section>"
        "<div style='height:1500px'></div>"
    )
    site.body = body
    next_stop = Stop("Works with your calendar", "It suggests meeting times.", 3.0)
    result = _film(site, body, tmp_path, STOP, next_stop)
    assert "tap" in result.actions
    assert [p.found for p in result.points] == [True, True]


def test_labels_that_sound_like_a_commitment_are_left_alone(site: Site, tmp_path: Path) -> None:
    labels = ["Signup", "Upgrade", "Unsubscribe", "Publish", "Confirm", "Purchase", "Log-in", "Deactivate", "Donate"]
    tabs = "".join(f"<button role=tab aria-selected=false>{label}</button><br>" for label in labels)
    result = _film(site, f"<h2>Pick a style</h2>{tabs}<div style='height:1500px'></div>", tmp_path)
    assert "tap" not in result.actions


def test_controls_in_a_language_we_cannot_judge_are_left_alone(site: Site, tmp_path: Path) -> None:
    result = _film(site, "<script>document.documentElement.lang='de'</script>" + LEAVES, tmp_path)
    assert "tap" not in result.actions


def test_without_controls_the_cursor_follows_the_text(site: Site, tmp_path: Path) -> None:
    result = _film(site, PLAIN, tmp_path)
    assert "point" in result.actions


def _demo_page(tmp_path: Path) -> str:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg is not installed")
    demo = tmp_path / "demo.mp4"
    colours = [
        "-f",
        "lavfi",
        "-i",
        "color=red:s=480x270:d=2:r=15",
        "-f",
        "lavfi",
        "-i",
        "color=blue:s=480x270:d=6:r=15",
    ]
    join = ["-filter_complex", "[0][1]concat=n=2", "-pix_fmt", "yuv420p", "-movflags", "+faststart"]
    subprocess.run([ffmpeg, "-v", "error", *colours, *join, str(demo)], check=True)
    source = "data:video/mp4;base64," + base64.b64encode(demo.read_bytes()).decode()
    return f"<h2>Pick a style</h2><video width=480 height=270 src='{source}'></video><div style='height:1500px'></div>"


def test_the_products_own_demo_is_played(site: Site, tmp_path: Path) -> None:
    body = _demo_page(tmp_path)
    result = _film(site, body, tmp_path / "out", intro_s=4.0)
    assert result.actions.count("demo") == 2, "in the opening, and again while the section is explained"
    red, _, blue = _pixel(result.path, result.points[0].end_s - 0.2, 400, 400)
    assert blue > 150 and red < 80, "the demo has moved on from its red start"


def test_tabs_are_opened_in_the_order_the_voice_mentions_them(site: Site, tmp_path: Path) -> None:
    tab = "<button role=tab aria-selected=false onclick=\"document.body.style.background='{}'\">{}</button>"
    body = "<h2>Pick a style</h2>" + tab.format("rgb(0,0,220)", "Formal") + tab.format("rgb(220,0,0)", "Friendly")
    stop = Stop("Pick a style", "Friendly comes first, then the formal style.", 7.0)
    result = _film(site, body + "<div style='height:1500px'></div>", tmp_path, stop)
    assert result.actions[-2:] == ["tap", "tap"]
    red, _, blue = _pixel(result.path, result.points[0].end_s - 0.2, 1060, 1900)
    assert blue > 150 and red < 80, "the formal tab was opened last"


def test_a_heavy_page_is_photographed_less_often_for_the_same_length(tmp_path: Path) -> None:
    ffmpeg = shutil.which("ffmpeg")
    if ffmpeg is None:
        pytest.skip("ffmpeg is not installed")
    picture = tmp_path / "photo.jpg"
    subprocess.run(
        [ffmpeg, "-v", "error", "-f", "lavfi", "-i", "color=red:s=64x64", "-frames:v", "1", str(picture)], check=True
    )

    class HeavyPage:
        photos = 0

        def screenshot(self, **_: object) -> bytes:
            self.photos += 1
            time.sleep(SLOW_PHOTO_S * 1.2)
            return picture.read_bytes()

        def evaluate(self, *_: object) -> float:
            return 0.0

    page = HeavyPage()
    with PageCamera(page, tmp_path / "out.mp4") as camera:
        camera.scroll_to(100.0)
        assert camera.now == pytest.approx(SCROLL_MIN_S, abs=0.05)
    assert page.photos <= SCROLL_MIN_S * FPS / 2 + 2


def test_the_action_points_are_reported_for_the_close_up(site: Site, tmp_path: Path) -> None:
    result = _film(site, TABS, tmp_path)
    point = result.points[0]
    taps = [e for e in result.events if e.kind == "tap"]
    arrives = min(f.at_s for f in result.focus if f.zoom > 1) + 0.5
    assert taps[0].start_s >= arrives, "timed from the click, not from the cursor setting off"
    assert taps and all(point.start_s <= e.start_s < e.end_s <= point.end_s for e in taps)
    closest = max(result.focus, key=lambda f: f.zoom)
    assert closest.zoom > 1.2 and point.start_s < closest.at_s < point.end_s
    assert 0 <= closest.x <= 1 and 0 < closest.y < 0.5, "above the captions"
    assert result.focus[-1].zoom == 1.0, "the whole page is shown again before the next section"


def test_the_page_stays_bright_while_the_cursor_points(site: Site, tmp_path: Path) -> None:
    result = _film(site, "<style>body{background:#fff}</style>" + PLAIN, tmp_path)
    red, _, _ = _pixel(result.path, result.points[0].end_s - 1.0, 1060, 1900)
    assert red > 200


def test_text_under_the_captions_is_not_pointed_at(site: Site, tmp_path: Path) -> None:
    low = "<h2>Pick a style</h2><div style='height:380px'></div><ul><li>A friendly tone for replies</li></ul>"
    result = _film(site, low + "<div style='height:1500px'></div>", tmp_path)
    assert "point" not in result.actions


def _edges(result: RecordingResult, left: float, right: float, at: float) -> tuple[float, float]:
    """Where a part of the 540 px wide page ends up on screen in the close-up that is on at this time."""
    now = [f for f in result.focus if f.at_s <= at][-1]
    middle, zoom = now.x * 540, now.zoom * 1.035  # the render also pushes in slowly
    return middle + (left - middle) * zoom, middle + (right - middle) * zoom


def test_close_ups_never_cut_off_the_text(site: Site, tmp_path: Path) -> None:
    items = "<ul style='list-style:none;margin:0;padding:0'><li style='width:{}px'>Friendly {}</li></ul>"
    body = (
        "<h2>Pick a style</h2>" + items.format(140, "tone") + items.format(400, "reply") + items.format(500, "change")
    )
    result = _film(site, body + "<div style='height:1500px'></div>", tmp_path, LONG_STOP)
    assert result.actions.count("point") == 3
    ends = [*(f.at_s for f in result.focus[1:]), result.points[0].end_s]
    for width, end in zip((140, 400, 500), ends, strict=True):
        left, right = _edges(result, 20, 20 + width, end - 0.1)
        assert left >= 0 and right <= 540, f"the {width} px wide line is cut off"


def _states(body: str) -> str:
    """Tells the site the state of every toggle once nothing has been pressed for a while."""
    report = "[...document.querySelectorAll('[aria-pressed]')].map(b=>b.id+b.ariaPressed).join('-')"
    script = f"let t;addEventListener('click',()=>{{clearTimeout(t);t=setTimeout(()=>fetch('/now-'+{report}),50)}})"
    return f"{body}<script>{script}</script><div style='height:1500px'></div>"


@pytest.mark.parametrize("bold", ["true", "false"])
def test_toggles_are_put_back_as_they_were(site: Site, tmp_path: Path, bold: str) -> None:
    toggle = "<button id={} aria-pressed={} onclick=\"ariaPressed=ariaPressed=='true'?'false':'true'\">{}</button>"
    buttons = toggle.format("a", bold, "Bold") + toggle.format("b", "false", "Friendly")
    buttons += toggle.format("c", "false", "Formal")
    result = _film(site, _states(f"<h2>Pick a style</h2><div>{buttons}</div>"), tmp_path, LONG_STOP)
    assert result.actions.count("tap") >= 2
    states = [path for path in site.asked if path.startswith("GET /now-")]
    assert states[-1] == f"GET /now-a{bold}-bfalse-cfalse"


def test_nothing_is_sent_through_a_worker(site: Site, tmp_path: Path) -> None:
    worker = "const s=new WebSocket('ws://LOC/socket');onmessage=()=>s.send('spend')"
    start = (
        f"<script>const w=new Worker(URL.createObjectURL(new Blob([`{worker}`.replace('LOC',location.host)])))</script>"
    )
    result = _film(site, start + LEAVES.replace("location.href='/away'", "w.postMessage(1)"), tmp_path)
    assert "tap" in result.actions
    assert site.socket_opened.is_set()
    assert not site.socket_got.wait(0.5)


def test_a_failure_during_a_close_up_shows_the_whole_page_again(
    site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("reels_bot.record.actions.RIPPLE_JS", "() => { throw new Error('site broke this') }")
    result = _film(site, TABS, tmp_path)
    assert [f.zoom for f in result.focus][-1] == 1.0
    assert result.focus[-1].at_s < result.points[0].end_s - 1


def test_one_slow_moment_does_not_give_up_the_demo(site: Site, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from reels_bot.record import actions

    real, calls = actions.time.monotonic, []

    class Clock:
        @staticmethod
        def monotonic() -> float:
            calls.append(1)
            return real() + (1000 if len(calls) == 2 else 0)  # the first look at the clock while the demo plays

    monkeypatch.setattr(actions, "time", Clock)
    result = _film(site, _demo_page(tmp_path), tmp_path / "out", intro_s=4.0)
    assert result.actions == ["demo"], "skipped in the opening, played in the section"


def test_the_demo_plays_forward_instead_of_jumping(site: Site, tmp_path: Path) -> None:
    count = (
        "<script>let n=0;document.querySelector('video').addEventListener('seeking',()=>fetch('/seek-'+ ++n))</script>"
    )
    _film(site, _demo_page(tmp_path) + count, tmp_path / "out", intro_s=4.0)
    assert len([path for path in site.asked if "/seek-" in path]) <= 4, "a jump for every frame takes minutes"


def _picture(width: int, alt: str = "The editor") -> str:
    svg = f"<svg xmlns='http://www.w3.org/2000/svg' width='{width}' height='{width * 9 // 16}'>"
    svg += "<rect width='100%' height='100%' fill='rgb(0,160,0)'/></svg>"
    src = base64.b64encode(svg.encode()).decode()
    return f"<h2>Pick a style</h2><img alt='{alt}' style='width:460px' src='data:image/svg+xml;base64,{src}'>"


def test_the_products_own_screenshot_is_shown_large(site: Site, tmp_path: Path) -> None:
    result = _film(site, _picture(1600) + "<div style='height:1500px'></div>", tmp_path, LONG_STOP, intro_s=0.5)
    shown = [e for e in result.events if e.kind == "picture"]
    assert len(shown) == 1, "each picture is used once"
    red, green, blue = _pixel(tmp_path / "recording.mp4", shown[0].start_s + 1.0, 540, 400)
    assert green > 130 and red < 60 and blue < 60
    after = _pixel(tmp_path / "recording.mp4", result.duration_s - 0.2, 20, 1800)
    assert min(after) > 200, "the page is uncovered again"


@pytest.mark.parametrize("body", [_picture(400), _picture(1600, "Company logo")], ids=["too small", "decoration"])
def test_pictures_that_show_nothing_are_not_enlarged(site: Site, tmp_path: Path, body: str) -> None:
    result = _film(site, body + "<div style='height:1500px'></div>", tmp_path, STOP, intro_s=0.5)
    assert "picture" not in [e.kind for e in result.events]


def test_floating_chat_bubbles_are_hidden_but_the_page_header_stays(site: Site, tmp_path: Path) -> None:
    bubble = "<div style='position:fixed;right:10px;bottom:10px;width:90px;height:90px;background:rgb(200,0,0)'></div>"
    header = "<div style='position:fixed;left:0;top:0;width:100%;height:50px;background:rgb(0,0,200)'></div>"
    _film(site, bubble + header + PLAIN, tmp_path, STOP, intro_s=1.0)
    assert min(_pixel(tmp_path / "recording.mp4", 0.5, 970, 1810)) > 200, "the bubble is gone"
    assert _pixel(tmp_path / "recording.mp4", 0.5, 540, 50)[2] > 150, "the header belongs to the page"


FORM = """
<form action='/buy' method='post'><h2>Pick a style</h2>
  <button type='button' aria-pressed='false'
    onclick="document.body.style.background='rgb(0,0,255)'">Movie style</button>
  <button aria-pressed='false' onclick="document.body.style.background='rgb(255,0,0)'">Classic style</button>
</form><div style='height:1500px'></div>
"""


def test_a_forms_own_switch_is_used_but_never_a_button_that_sends_it(site: Site, tmp_path: Path) -> None:
    result = _film(site, FORM, tmp_path, STOP, intro_s=0.5)
    assert "tap" in [e.kind for e in result.events]
    red, _, blue = _pixel(tmp_path / "recording.mp4", result.duration_s - 0.2, 900, 1500)
    assert blue > 150 and red < 100, "only the switch was pressed"
