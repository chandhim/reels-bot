"""Films a web page frame by frame.

Live screen recording drops to a few frames per second while a page scrolls and compresses text badly. Here the
page is moved a little, photographed at full quality, and moved again, so every scroll is a true 30 fps.
"""

from __future__ import annotations

import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from types import TracebackType
from typing import Any

FPS = 30
JPEG_QUALITY = 92
SLOW_PHOTO_S = 0.12  # pages this heavy are moved at 15 fps, or filming would take many minutes
HOLD_TICKS = 2  # while the page stands still, 15 photos a second are enough for its own animations
SCROLL_MIN_S, SCROLL_MAX_S = 0.8, 1.8
SCROLL_PX_PER_S = 1400
DRIFT_PX_PER_S = 28.0
FFMPEG_CLOSE_S = 120


class CameraError(RuntimeError):
    pass


def ease(p: float) -> float:
    """Slow start, slow stop."""
    return 4 * p**3 if p < 0.5 else 1 - (-2 * p + 2) ** 3 / 2


class PageCamera:
    def __init__(self, page: Any, out_path: Path) -> None:
        self.page = page
        self.frames = 0
        self._photo_s = 0.0
        self._errors = tempfile.TemporaryFile()  # noqa: SIM115 - closed in __exit__
        color = "scale=out_color_matrix=bt709:out_range=tv,format=yuv420p"
        tags = ["-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709", "-color_range", "tv"]
        source = ["ffmpeg", "-y", "-v", "error", "-f", "image2pipe", "-c:v", "mjpeg", "-framerate", str(FPS), "-i", "-"]
        encode = ["-vf", color, "-c:v", "libx264", "-preset", "veryfast", "-crf", "16"]
        self._ffmpeg = subprocess.Popen(
            [*source, *encode, *tags, "-movflags", "+faststart", str(out_path)],
            stdin=subprocess.PIPE,
            stderr=self._errors,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    @property
    def now(self) -> float:
        """Position in the finished video, in seconds."""
        return self.frames / FPS

    def shoot(self, ticks: int = 1) -> None:
        started = time.monotonic()
        photo = self.page.screenshot(type="jpeg", quality=JPEG_QUALITY)
        self._photo_s = time.monotonic() - started
        assert self._ffmpeg.stdin is not None
        try:
            for _ in range(ticks):
                self._ffmpeg.stdin.write(photo)
        except OSError as exc:
            raise CameraError(f"FFmpeg stopped while filming: {self._error_text()}") from exc
        self.frames += ticks

    def hold(self, seconds: float) -> None:
        """Film the page standing still, in real time so its own animations look natural."""
        for _ in range(round(seconds * FPS / HOLD_TICKS)):
            started = time.monotonic()
            self.shoot(HOLD_TICKS)
            rest = HOLD_TICKS / FPS - (time.monotonic() - started)
            if rest > 0:
                self.page.wait_for_timeout(rest * 1000)

    def scroll_seconds(self, target_y: float) -> float:
        return min(SCROLL_MAX_S, max(SCROLL_MIN_S, abs(target_y - self._scroll_y()) / SCROLL_PX_PER_S))

    def scroll_to(self, target_y: float) -> None:
        self._glide(self._scroll_y(), target_y, self.scroll_seconds(target_y), ease)

    def drift(self, seconds: float) -> None:
        """Keep moving slowly down the section while the voice talks about it."""
        start = self._scroll_y()
        self._glide(start, start + DRIFT_PX_PER_S * seconds, seconds, lambda p: p)

    def move(
        self,
        start: tuple[float, float],
        end: tuple[float, float],
        seconds: float,
        place: Callable[[tuple[float, float]], None],
    ) -> None:
        """Film something travelling between two places on the screen."""

        def at(p: float) -> None:
            place((start[0] + (end[0] - start[0]) * p, start[1] + (end[1] - start[1]) * p))

        self._animate(seconds, lambda p: at(ease(p)))

    def _animate(self, seconds: float, show: Callable[[float], None]) -> None:
        """Film a change from 0 to 1 that takes `seconds`."""
        steps = max(1, round(seconds * FPS))
        done = 0
        while done < steps:
            ticks = min(steps - done, HOLD_TICKS if self._photo_s > SLOW_PHOTO_S else 1)
            done += ticks
            show(done / steps)
            self.shoot(ticks)

    def _scroll_y(self) -> float:
        return float(self.page.evaluate("window.scrollY"))

    def _glide(self, start: float, end: float, seconds: float, curve: Callable[[float], float]) -> None:
        def show(p: float) -> None:
            y = start + (end - start) * curve(p)
            self.page.evaluate("(y) => window.scrollTo({top: y, behavior: 'instant'})", y)

        self._animate(seconds, show)

    def _error_text(self) -> str:
        self._errors.seek(0)
        return self._errors.read()[-500:].decode("utf-8", "replace")

    def __enter__(self) -> PageCamera:
        return self

    def __exit__(self, kind: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None) -> None:
        try:
            if kind is not None:
                self._ffmpeg.kill()
                self._ffmpeg.wait()
                return
            assert self._ffmpeg.stdin is not None
            self._ffmpeg.stdin.close()
            if self._ffmpeg.wait(timeout=FFMPEG_CLOSE_S) != 0:
                raise CameraError(f"FFmpeg could not save the recording: {self._error_text()}")
        finally:
            self._errors.close()
