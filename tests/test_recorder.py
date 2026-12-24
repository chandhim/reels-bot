"""The real recorder against a local page: the page must fill the frame, even with a strict CSP."""

from __future__ import annotations

import http.server
import shutil
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path

import pytest

from reels_bot.interfaces import Stop
from reels_bot.media import FFmpeg
from reels_bot.record.recorder import PlaywrightRecorder

PAGE = (
    b"""<!doctype html><title>Tool</title><body style="margin:0;background:rgb(200,30,30)">
<h1>Write emails faster</h1><p>"""
    + b"It drafts a clear reply from a few short notes. " * 20
    + b"""</p>
<div style="height:2000px"></div><h2>Works with your calendar</h2><p>Suggests good meeting times.</p>
<div style="height:3000px"></div></body>"""
)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Security-Policy", "default-src 'none'; style-src-attr 'unsafe-inline'")
        self.end_headers()
        self.wfile.write(PAGE)

    def log_message(self, *args: object) -> None:
        pass


@pytest.fixture
def site() -> Iterator[str]:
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
