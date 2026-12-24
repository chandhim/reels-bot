"""The real recorder against a local page: the page must fill the frame, even with a strict CSP."""

from __future__ import annotations

import http.server
import shutil
import subprocess
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import TypeVar

import pytest

from reels_bot.interfaces import PageSnapshot, Stop
from reels_bot.media import FFmpeg
from reels_bot.record import recorder
from reels_bot.record.browser import PageTimeout
from reels_bot.record.recorder import PlaywrightPages, PlaywrightRecorder

PAGE = (
    b"""<!doctype html><title>Tool</title><body style="margin:0;background:rgb(200,30,30)">
<h1>Write emails faster</h1><p>"""
    + b"It drafts a clear reply from a few short notes. " * 20
    + b"""</p>
<div style="height:2000px"></div><h2>Works with your calendar</h2><p>Suggests good meeting times.</p>
<div style="height:3000px"></div></body>"""
)

# The frame is far below the screen, so the browser never starts loading it.
LAZY_FRAME_PAGE = b"""<!doctype html><title>Lazy</title><h1>Write emails faster</h1>
<div style="height:20000px"></div><iframe loading="lazy" src="/frame"></iframe>"""

# The page loads, then its script never gives control back.
FROZEN_PAGE = b"""<!doctype html><title>Frozen</title><h1>Hello</h1>
<script>setTimeout(() => { while (true) {} }, 500)</script>"""

SPECIAL_PAGES = {"/lazy": LAZY_FRAME_PAGE, "/frozen": FROZEN_PAGE}
GIVE_UP_S = 25.0
HIGHEST_BLOCKED_PORT = 10080  # Chromium refuses to open some ports up to this one
_T = TypeVar("_T")


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        if self.path not in SPECIAL_PAGES:
            self.send_header("Content-Security-Policy", "default-src 'none'; style-src-attr 'unsafe-inline'")
        self.end_headers()
        self.wfile.write(SPECIAL_PAGES.get(self.path, PAGE))

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def site() -> Iterator[str]:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    while server.server_port <= HIGHEST_BLOCKED_PORT:
        server.server_close()
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/"
    server.shutdown()
    server.server_close()


def _pixel(video: Path, at: float, x: int, y: int) -> bytes:
    args = [str(shutil.which("ffmpeg")), "-v", "error", "-ss", str(at), "-i", str(video), "-frames:v", "1"]
    args += ["-vf", f"crop=2:2:{x}:{y}", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"]
    return subprocess.run(args, capture_output=True, check=True).stdout[:3]


def test_films_each_section_for_as_long_as_asked(site: str, tmp_path: Path) -> None:
    sync_api = pytest.importorskip("playwright.sync_api")
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        pytest.skip("ffmpeg is not installed")
    stops = [
        Stop("Write emails faster", "It drafts a reply.", 2.0),
        Stop("This phrase was removed", "It finds meeting times in your calendar.", 3.0),
    ]
    try:
        result = PlaywrightRecorder(FFmpeg()).record(site, stops, tmp_path, 1.0)
    except sync_api.Error as exc:
        if "Executable doesn't exist" in str(exc):
            pytest.skip("Chromium is not installed")
        raise
    info = FFmpeg().probe(result.path)
    assert (info.width, info.height, info.fps) == (1080, 1920, 30.0)
    first, second = result.points
    assert first.found and first.end_s - first.start_s == pytest.approx(2.0, abs=0.2)
    assert not second.found and second.end_s - second.start_s == pytest.approx(3.0, abs=0.2)
    red, green, _ = _pixel(result.path, 0.5, 1000, 1800)
    assert red > 150 and green < 90, "the page fills the frame to the corner"
    red, green, _ = _pixel(result.path, second.start_s + 2.4, 540, 1900)
    assert red < 160, "outside the outlined section the page is dimmed, so the fallback found one"


def _finish(work: Callable[[], _T]) -> _T:
    """Run browser work that may hang, so that a hang fails the test instead of blocking the suite."""
    sync_api = pytest.importorskip("playwright.sync_api")
    results: list[_T] = []
    errors: list[Exception] = []

    def run() -> None:
        try:
            results.append(work())
        except Exception as exc:
            errors.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    thread.join(GIVE_UP_S)
    assert not thread.is_alive(), f"still hanging after {GIVE_UP_S:.0f} seconds"
    if errors:
        if isinstance(errors[0], sync_api.Error) and "Executable doesn't exist" in str(errors[0]):
            pytest.skip("Chromium is not installed")
        raise errors[0]
    return results[0]


def test_page_with_an_unloaded_lazy_frame_is_read(site: str) -> None:
    snapshot: PageSnapshot = _finish(lambda: PlaywrightPages().load(site + "lazy"))
    assert snapshot.status == 200
    assert "Write emails faster" in snapshot.text


def test_loading_a_frozen_page_stops_at_the_time_limit(site: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recorder, "PAGE_LIMIT_S", 6.0)
    with pytest.raises(PageTimeout, match="longer than 6 seconds"):
        _finish(lambda: PlaywrightPages().load(site + "frozen"))


def test_filming_a_frozen_page_stops_at_the_time_limit(
    site: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(recorder, "RECORD_LIMIT_S", 6.0)
    with pytest.raises(PageTimeout, match="longer than 6 seconds"):
        _finish(lambda: PlaywrightRecorder(FFmpeg()).record(site + "frozen", [], tmp_path, 1.0))
