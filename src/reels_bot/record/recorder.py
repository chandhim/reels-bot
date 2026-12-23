"""Screen recording of a tool's homepage with Playwright (FR-SCR-1, FR-REC-1..5)."""

from __future__ import annotations

import re
import shutil
from pathlib import Path
from typing import TYPE_CHECKING, Any

from reels_bot.interfaces import Media, PageBlocked, PageSnapshot, PointTiming, RecordingResult
from reels_bot.ops.log import external_call, log_event
from reels_bot.record.capture import FrameCapture
from reels_bot.record.detect import blocked_reason

if TYPE_CHECKING:
    from playwright._impl._api_structures import ViewportSize

    from reels_bot.db.repo import Repo

# A phone-like portrait layout. With device_scale_factor 2, screenshots are exactly 1080x1920 (see capture.py).
VIEWPORT: ViewportSize = {"width": 540, "height": 960}
NAV_TIMEOUT_MS = 30_000
MIN_RECORDING_S = 20.0
MAX_RECORDING_S = 35.0
HOLD_S = 2.5
INTRO_HOLD_S = 1.5
SCROLL_S = 1.2
PAD_STEP_PX = 420
PAD_SCROLL_S = 1.4
PAD_PAUSE_S = 0.5
RETURN_TO_TOP_S = 2.0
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
html { scroll-behavior: auto !important; } /* capture.py moves the scroll itself, frame by frame */
"""

TARGET_Y_JS = """
(el) => {
  const rect = el.getBoundingClientRect();
  return Math.max(0, Math.round(window.scrollY + rect.top - window.innerHeight * 0.35));
}
"""

# The last scroll position that still shows page content: one screen above the footer.
CONTENT_LIMIT_JS = """
() => {
  const max = Math.max(0, document.documentElement.scrollHeight - window.innerHeight);
  const footer = document.querySelector('footer, [role="contentinfo"]');
  if (!footer) return Math.round(max * 0.85);
  const top = footer.getBoundingClientRect().top + window.scrollY;
  return Math.max(0, Math.min(max, Math.round(top - window.innerHeight)));
}
"""

FIND_TEXT_JS = """
(needle) => {
  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
  const want = norm(needle);
  const inFooter = (el) => !!el.closest('footer, [role="contentinfo"]');
  const walker = document.createTreeWalker(document.body, NodeFilter.SHOW_ELEMENT);
  let best = null, bestLen = Infinity, bestFooter = true;
  while (walker.nextNode()) {
    const el = walker.currentNode;
    const txt = norm(el.innerText);
    if (!txt.includes(want)) continue;
    const r = el.getBoundingClientRect();
    if (r.width === 0 || r.height === 0) continue;
    const footer = inFooter(el);  // the same words in a footer link are a worse shot than the page section
    if (best === null || (bestFooter && !footer) || (footer === bestFooter && txt.length < bestLen)) {
      best = el; bestLen = txt.length; bestFooter = footer;
    }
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


def recording_context_options() -> dict[str, Any]:
    """Browser context for recording. No Playwright video recorder: it captures at CSS size and would override
    the full-resolution capture. bypass_csp only lets our own highlight <style> apply on sites whose Content
    Security Policy forbids inline styles; it does not touch bot checks (FR-REC-4)."""
    return {"viewport": VIEWPORT, "device_scale_factor": 2, "locale": "en-US", "bypass_csp": True}


class PlaywrightRecorder:
    """Recorder: scrolls to each target, highlights it, and captures every frame (FR-REC-1..5)."""

    def __init__(self, media: Media, repo: Repo | None = None) -> None:
        self.media = media
        self.repo = repo

    def record(self, url: str, targets: list[str], out_dir: Path) -> RecordingResult:
        from playwright.sync_api import sync_playwright

        out_dir.mkdir(parents=True, exist_ok=True)
        frames_dir = out_dir / "frames"
        shutil.rmtree(frames_dir, ignore_errors=True)
        with external_call(self.repo, "playwright", "record") as rec, sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                page = browser.new_context(**recording_context_options()).new_page()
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
                page.wait_for_timeout(300)
                capture = FrameCapture(page, frames_dir)
                limit = int(page.evaluate(CONTENT_LIMIT_JS))
                capture.hold(INTRO_HOLD_S)
                timings = self._visit_targets(page, capture, targets, limit)
                self._pad_to_minimum(capture, limit)
            finally:
                browser.close()
        final = out_dir / "recording.mp4"
        self.media.frames_to_video(capture.entries(), final)
        shutil.rmtree(frames_dir, ignore_errors=True)
        duration = self.media.duration(final)
        log_event("recorded", url=url, duration_s=round(duration, 2), cookies=clicked, scroll_limit=limit)
        return RecordingResult(final, duration, timings)

    def _visit_targets(self, page: Any, capture: FrameCapture, targets: list[str], limit: int) -> list[PointTiming]:
        timings: list[PointTiming] = []
        for index, target in enumerate(targets):
            start = capture.time_s
            found = bool(page.evaluate(FIND_TEXT_JS, target))
            if found:
                el = page.locator("[data-reels-bot-target='1']").first
                capture.scroll_to(min(int(el.evaluate(TARGET_Y_JS)), limit), SCROLL_S)
                el.evaluate("(e) => e.classList.add('reels-bot-highlight')")
                capture.hold(HOLD_S)
                el.evaluate(
                    "(e) => { e.classList.remove('reels-bot-highlight'); e.removeAttribute('data-reels-bot-target'); }"
                )
            else:
                capture.scroll_to(min(capture.scroll_y() + PAD_STEP_PX, limit), SCROLL_S)
                capture.hold(HOLD_S)
            end = capture.time_s
            timings.append(PointTiming(index, round(start, 3), round(end, 3), found))
            if end > MAX_RECORDING_S - HOLD_S:
                break
        return timings

    def _pad_to_minimum(self, capture: FrameCapture, limit: int) -> None:
        """Slow scroll through the content until the recording is MIN_RECORDING_S long (FR-REC-3).
        At the content limit it glides back to the top instead of scrolling into the footer."""
        while capture.time_s < MIN_RECORDING_S:
            y = capture.scroll_y()
            if limit <= 0:
                capture.hold(MIN_RECORDING_S - capture.time_s)
            elif y >= limit - 10:
                capture.scroll_to(0, RETURN_TO_TOP_S)
            else:
                capture.scroll_to(min(y + PAD_STEP_PX, limit), PAD_SCROLL_S)
                capture.hold(PAD_PAUSE_S)
