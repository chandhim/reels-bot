"""Frame-by-frame page capture at full device resolution (1080x1920).

Playwright's video recorder and Chrome's screencast both capture in CSS pixels (540x960 here), so the old
recordings were upscaled 2x and looked soft. Screenshots honour device_scale_factor, so this module steps the
scroll itself, one 30 fps frame at a time, and screenshots each frame. Time is counted in frames, not wall clock:
playback is smooth however long each screenshot takes.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

FPS = 30
HOLD_SAMPLE_EVERY = 6  # while holding still, take a fresh screenshot 5 times a second so live UI keeps moving
JPEG_QUALITY = 92
SCROLL_JS = "(y) => { window.scrollTo(0, y); return window.scrollY; }"
SCROLL_Y_JS = "() => Math.round(window.scrollY)"


def eased_positions(start: int, end: int, frames: int) -> list[int]:
    """Scroll positions for each frame of an ease-in-out move from start to end (last one is end)."""
    if frames <= 0:
        return []
    out = []
    for i in range(1, frames + 1):
        p = i / frames
        ease = 2 * p * p if p < 0.5 else 1 - ((-2 * p + 2) ** 2) / 2
        out.append(round(start + (end - start) * ease))
    return out


class FrameCapture:
    """Collects JPEG frames and how long each one stays on screen."""

    def __init__(self, page: Any, frames_dir: Path) -> None:
        self.page = page
        self.dir = frames_dir
        self.dir.mkdir(parents=True, exist_ok=True)
        self._entries: list[tuple[Path, int]] = []  # (frame file, number of video frames it lasts)
        self._frames = 0

    @property
    def time_s(self) -> float:
        return self._frames / FPS

    def scroll_y(self) -> int:
        return int(self.page.evaluate(SCROLL_Y_JS))

    def shot(self) -> None:
        path = self.dir / f"{len(self._entries):05d}.jpg"
        path.write_bytes(self.page.screenshot(type="jpeg", quality=JPEG_QUALITY, animations="allow", caret="initial"))
        self._entries.append((path, 1))
        self._frames += 1

    def _repeat(self) -> None:
        if not self._entries:
            self.shot()
            return
        path, count = self._entries[-1]
        self._entries[-1] = (path, count + 1)
        self._frames += 1

    def hold(self, seconds: float) -> None:
        for i in range(round(seconds * FPS)):
            if i % HOLD_SAMPLE_EVERY == 0:
                self.shot()
            else:
                self._repeat()

    def scroll_to(self, y: int, seconds: float) -> None:
        start = self.scroll_y()
        if abs(y - start) < 2:
            self.hold(seconds)
            return
        for position in eased_positions(start, y, round(seconds * FPS)):
            self.page.evaluate(SCROLL_JS, position)
            self.shot()

    def entries(self) -> list[tuple[Path, float]]:
        """(frame file, seconds on screen), in order, for FFmpeg."""
        return [(path, count / FPS) for path, count in self._entries]
