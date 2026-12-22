"""Screen recording of a tool's homepage with Playwright (FR-SCR-1, FR-REC-1..5)."""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import TYPE_CHECKING, Any

from reels_bot.interfaces import Media, PageBlocked, PageSnapshot, PointTiming, RecordingResult
from reels_bot.ops.log import external_call, log_event
from reels_bot.record.detect import blocked_reason

if TYPE_CHECKING:
    from playwright._impl._api_structures import RecordVideoSize, ViewportSize

    from reels_bot.db.repo import Repo

VIEWPORT: ViewportSize = {"width": 540, "height": 960}  # portrait, a phone-like layout
# Playwright records in CSS pixels and never scales up, so the video must match the viewport;
# media.to_vertical then upscales it 2x to 1080x1920.
VIDEO_SIZE: RecordVideoSize = {"width": 540, "height": 960}
NAV_TIMEOUT_MS = 30_000
MIN_RECORDING_S = 20.0
MAX_RECORDING_S = 35.0
HOLD_S = 2.5
INTRO_HOLD_S = 1.5
MAX_PAGE_CHARS = 8000

# FR-REC-2: most privacy-friendly option first.
COOKIE_SELECTORS_REJECT = [
    "#onetrust-reject-all-handler",
    "#CybotCookiebotDialogBodyButtonDecline",
    "button.cc-deny",
    "[data-testid='uc-deny-all-button']",
    "button#didomi-notice-disagree-button",
    ".cmp-reject-all",
]
COOKIE_SELECTORS_NECESSARY = [
    "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowallSelection[aria-label*='necessary' i]",
    "button[aria-label*='necessary' i]",
]
COOKIE_SELECTORS_ACCEPT = [
    "#onetrust-accept-btn-handler",
    "#CybotCookiebotDialogBodyLevelButtonLevelOptinAllowAll",
    "button.cc-allow",
    "[data-testid='uc-accept-all-button']",
    "button#didomi-notice-agree-button",
]
COOKIE_TEXT_ORDER = [
    re.compile(r"^(reject|decline|deny|refuse)( all)?( cookies)?$", re.I),
    re.compile(
        r"^(only )?(strictly )?necessary( cookies)?( only)?$|^essential( cookies)?( only)?$|^use necessary",
        re.I,
    ),
    re.compile(r"^(accept|allow|agree|got it|ok|i agree|accept all|allow all)( cookies)?( all)?$", re.I),
]

HIGHLIGHT_CSS = """
.reels-bot-highlight {
  outline: 6px solid #ffd400 !important;
  outline-offset: 6px !important;
  border-radius: 6px !important;
  box-shadow: 0 0 0 9999px rgba(0,0,0,0.25) !important;
  transition: outline-color 0.3s ease;
}
html { scroll-behavior: smooth !important; }
"""

SMOOTH_SCROLL_JS = """
(el) => {
  const rect = el.getBoundingClientRect();
  const target = window.scrollY + rect.top - window.innerHeight * 0.35;
  const start = window.scrollY, dist = target - start, dur = 1200;
  return new Promise((resolve) => {
    const t0 = performance.now();
    function step(now) {
      const p = Math.min(1, (now - t0) / dur);
      const ease = p < 0.5 ? 2 * p * p : 1 - Math.pow(-2 * p + 2, 2) / 2;
      window.scrollTo(0, start + dist * ease);
      if (p < 1) requestAnimationFrame(step); else resolve(true);
    }
    requestAnimationFrame(step);
  });
}
"""

FIND_TEXT_JS = """
(needle) => {
  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
  const want = norm(needle);
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
  let best = null, bestLen = Infinity;
  while (walker.nextNode()) {
    const el = walker.currentNode;
    const txt = norm(el.innerText);
    if (!txt.includes(want)) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    if (txt.length < bestLen) { best = el; bestLen = txt.length; }
  }
  if (best) { best.setAttribute('data-reels-bot-target', '1'); return true; }
  return false;
}
"""


def readable_text(raw: str) -> str:
    lines = [re.sub(r"\s+", " ", line).strip() for line in raw.splitlines()]
    return "\n".join(line for line in lines if line)[:MAX_PAGE_CHARS]


def _dismiss_cookies(page: Any) -> str | None:
    """Click the most privacy-friendly cookie option found. Returns what was clicked."""
    for group in (COOKIE_SELECTORS_REJECT, COOKIE_SELECTORS_NECESSARY, COOKIE_SELECTORS_ACCEPT):
        for selector in group:
            try:
                loc = page.locator(selector).first
                if loc.count() and loc.is_visible():
                    loc.click(timeout=2000)
                    return selector
            except Exception:
                continue
    for pattern in COOKIE_TEXT_ORDER:
        for frame in page.frames:
            try:
                loc = frame.get_by_role("button", name=pattern).first
                if loc.count() and loc.is_visible():
                    loc.click(timeout=2000)
                    return pattern.pattern
            except Exception:
                continue
    return None


class PlaywrightPages:
    """PageLoader: loads a page and returns its readable text (FR-SCR-1)."""

    def __init__(self, repo: Repo | None = None) -> None:
        self.repo = repo

    def load(self, url: str) -> PageSnapshot:
        from playwright.sync_api import sync_playwright

        with external_call(self.repo, "playwright", "load_page") as rec, sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                context = browser.new_context(viewport=VIEWPORT, device_scale_factor=2, locale="en-US")
                page = context.new_page()
                response = page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                page.wait_for_timeout(2500)
                status = response.status if response else 0
                rec.status = status
                _dismiss_cookies(page)
                text = readable_text(page.inner_text("body"))
                return PageSnapshot(url, page.url, status, text, page.content(), page.title())
            finally:
                browser.close()


def recording_context_options(raw_dir: Path) -> dict[str, Any]:
    """Browser context for recording. bypass_csp only lets our own highlight <style> apply on sites whose
    Content Security Policy forbids inline styles; it does not touch bot checks (FR-REC-4)."""
    return {
        "viewport": VIEWPORT,
        "device_scale_factor": 2,
        "locale": "en-US",
        "record_video_dir": str(raw_dir),
        "record_video_size": VIDEO_SIZE,
        "bypass_csp": True,
    }


class PlaywrightRecorder:
    """Recorder: scrolls to each target, highlights it, and records the screen (FR-REC-1..5)."""

    def __init__(self, media: Media, repo: Repo | None = None) -> None:
        self.media = media
        self.repo = repo

    def record(self, url: str, targets: list[str], out_dir: Path) -> RecordingResult:
        from playwright.sync_api import sync_playwright

        out_dir.mkdir(parents=True, exist_ok=True)
        raw_dir = out_dir / "raw_video"
        raw_dir.mkdir(exist_ok=True)
        with external_call(self.repo, "playwright", "record") as rec, sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                context = browser.new_context(**recording_context_options(raw_dir))
                page = context.new_page()
                clock0 = time.monotonic()
                response = page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                page.wait_for_timeout(2500)
                rec.status = response.status if response else 0
                clicked = _dismiss_cookies(page)
                if clicked:
                    page.wait_for_timeout(800)
                snapshot = PageSnapshot(
                    url,
                    page.url,
                    rec.status if isinstance(rec.status, int) else 0,
                    page.inner_text("body"),
                    page.content(),
                )
                reason = blocked_reason(snapshot)
                if reason:
                    raise PageBlocked(reason)  # FR-REC-4: never try to bypass
                page.add_style_tag(content=HIGHLIGHT_CSS)
                page.evaluate("window.scrollTo(0, 0)")
                content_start = time.monotonic() - clock0
                page.wait_for_timeout(int(INTRO_HOLD_S * 1000))
                timings = self._visit_targets(page, targets, clock0, content_start)
                self._pad_to_minimum(page, clock0, content_start)
                video = page.video
                context.close()
                raw_path = Path(video.path()) if video else None
            finally:
                browser.close()
        if raw_path is None or not raw_path.exists():
            raise RuntimeError("Playwright did not produce a video file")
        final = out_dir / "recording.mp4"
        self.media.to_vertical(raw_path, final, start_s=content_start)
        duration = self.media.duration(final)
        log_event("recorded", url=url, duration_s=round(duration, 2), cookies=clicked)
        return RecordingResult(final, duration, timings)

    def _visit_targets(self, page: Any, targets: list[str], clock0: float, offset: float) -> list[PointTiming]:
        timings: list[PointTiming] = []
        hold_ms = int(HOLD_S * 1000)
        for index, target in enumerate(targets):
            start = time.monotonic() - clock0 - offset
            found = bool(page.evaluate(FIND_TEXT_JS, target))
            if found:
                el = page.locator("[data-reels-bot-target='1']").first
                el.evaluate(SMOOTH_SCROLL_JS)
                el.evaluate("(e) => e.classList.add('reels-bot-highlight')")
                page.wait_for_timeout(hold_ms)
                el.evaluate(
                    "(e) => { e.classList.remove('reels-bot-highlight'); e.removeAttribute('data-reels-bot-target'); }"
                )
            else:
                page.mouse.wheel(0, 500)
                page.wait_for_timeout(hold_ms)
            end = time.monotonic() - clock0 - offset
            timings.append(PointTiming(index, round(start, 3), round(end, 3), found))
            if end > MAX_RECORDING_S - HOLD_S:
                break
        return timings

    def _pad_to_minimum(self, page: Any, clock0: float, offset: float) -> None:
        """Slow scroll until the recording is at least MIN_RECORDING_S long (FR-REC-3)."""
        while time.monotonic() - clock0 - offset < MIN_RECORDING_S:
            page.mouse.wheel(0, 250)
            page.wait_for_timeout(700)
