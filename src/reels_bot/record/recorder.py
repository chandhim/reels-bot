"""Screen recording of a tool's homepage with Playwright (FR-SCR-1, FR-REC-1..5)."""

from __future__ import annotations

import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from reels_bot.interfaces import Media, PageBlocked, PageSnapshot, PointTiming, RecordingResult, Stop
from reels_bot.ops.log import external_call, log_event
from reels_bot.record.camera import PageCamera
from reels_bot.record.detect import blocked_reason

if TYPE_CHECKING:
    from playwright._impl._api_structures import ViewportSize

    from reels_bot.db.repo import Repo

SCALE = 2
VIEWPORT: ViewportSize = {"width": 540, "height": 960}  # portrait; photographed at 2x, so 1080x1920
NAV_TIMEOUT_MS = 30_000
MAX_RECORDING_S = 60.0
MIN_DRIFT_S = 0.5
SPOTLIGHT_S = 3.0  # how long the section stays outlined before the page moves on slowly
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

HIDE_CSS = """
html { scroll-behavior: auto !important; }
::-webkit-scrollbar { display: none !important; }
"""

# A box drawn over the page, so the site's own styles cannot hide or clip it.
SPOTLIGHT_JS = """
(target) => {
  // Outline the whole section the phrase belongs to, as long as it stays a clear part of the screen.
  let el = target;
  while (el.parentElement && el.parentElement.getBoundingClientRect().height <= window.innerHeight * 0.38) {
    el = el.parentElement;
  }
  const r = el.getBoundingClientRect(), pad = 10, box = document.createElement('div');
  box.id = 'reels-bot-spotlight';
  const left = Math.max(6, r.left - pad), right = Math.min(window.innerWidth - 6, r.right + pad);
  Object.assign(box.style, {
    position: 'absolute', left: left + window.scrollX + 'px', top: r.top + window.scrollY - pad + 'px',
    width: right - left + 'px', height: r.height + 2 * pad + 'px', boxSizing: 'border-box',
    border: '4px solid #ffd400', borderRadius: '14px', boxShadow: '0 0 0 9999px rgba(0,0,0,0.32)',
    zIndex: 2147483647, pointerEvents: 'none', opacity: 0, transition: 'opacity 0.35s ease',
  });
  document.documentElement.appendChild(box);
  requestAnimationFrame(() => { box.style.opacity = 1; });
}
"""
SPOTLIGHT_OFF_JS = "() => { const b = document.getElementById('reels-bot-spotlight'); if (b) b.style.opacity = 0; }"
CLEAR_JS = """
() => {
  document.getElementById('reels-bot-spotlight')?.remove();
  document.querySelectorAll('[data-reels-bot-target]').forEach((e) => e.removeAttribute('data-reels-bot-target'));
}
"""

# Finds the element that best matches the wanted phrase. The words may be split over elements or slightly
# reworded, so the smallest element holding most of them is accepted. If the site changed and the phrase is
# gone, the section that shares most words with the narration is used.
FIND_TEXT_JS = """
([needle, narration]) => {
  const norm = (s) => (s || '').toLowerCase().replace(/[^\\p{L}\\p{N}]+/gu, ' ').trim();
  const want = norm(needle), words = [...new Set(want.split(' '))];
  const maxChars = Math.max(160, want.length * 3);
  let best = null, bestScore = 0.7, bestLen = Infinity;
  for (const el of document.body.querySelectorAll('*')) {
    if (['SCRIPT', 'STYLE', 'NOSCRIPT', 'OPTION'].includes(el.tagName)) continue;
    const r = el.getBoundingClientRect();
    if (r.width < 20 || r.height < 8 || r.height > window.innerHeight * 0.8 || !el.checkVisibility()) continue;
    const text = norm(el.innerText);
    if (!text || (text.length > maxChars && !text.includes(want))) continue;
    const have = new Set(text.split(' '));
    const score = text.includes(want) ? 1 : words.filter((w) => have.has(w)).length / words.length;
    if (score > bestScore || (score === bestScore && text.length < bestLen)) {
      best = el; bestScore = score; bestLen = text.length;
    }
  }
  const matched = Boolean(best);
  const topOf = (e) => e.getBoundingClientRect().top + window.scrollY;
  const seen = (window.__reelsBotSeen = window.__reelsBotSeen || []);
  if (!best) {
    const common = new Set(
      'the and for you your with that this from can are its into which have when before they'.split(' '));
    const spoken = [...new Set(norm(narration).split(' '))].filter((w) => w.length > 2 && !common.has(w));
    const heads = [...document.querySelectorAll('h1, h2, h3')].filter((h) => h.checkVisibility() && h.innerText.trim());
    let bestHits = 0;
    heads.forEach((h, i) => {
      const y = topOf(h), end = i + 1 < heads.length ? topOf(heads[i + 1]) : y + 600;
      if (seen.some((s) => Math.abs(s - y) < 200)) return;
      const range = document.createRange();
      range.setStartBefore(h);
      if (heads[i + 1]) range.setEndBefore(heads[i + 1]); else range.setEndAfter(document.body.lastChild);
      const have = new Set(norm(range.toString().slice(0, 1500)).split(' '));
      const hits = end > y ? spoken.filter((w) => have.has(w)).length : 0;
      if (hits > bestHits) { best = h; bestHits = hits; }
    });
  }
  if (!best) return null;
  best.setAttribute('data-reels-bot-target', '1');
  const r = best.getBoundingClientRect();
  seen.push(topOf(best));
  return {matched, y: Math.max(0, window.scrollY + r.top - window.innerHeight * 0.3)};
}
"""

# Pages load pictures and fade sections in only when they are reached; visit everything once before filming.
WARM_UP_JS = """
async () => {
  const step = window.innerHeight * 0.8, end = Math.min(document.body.scrollHeight, 12000);
  for (let y = 0; y < end; y += step) {
    window.scrollTo({top: y, behavior: 'instant'});
    await new Promise((done) => setTimeout(done, 120));
  }
  window.scrollTo({top: 0, behavior: 'instant'});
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
                context = browser.new_context(viewport=VIEWPORT, device_scale_factor=SCALE, locale="en-US")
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


class PlaywrightRecorder:
    """Recorder: scrolls to each target, highlights it, and records the screen (FR-REC-1..5)."""

    def __init__(self, media: Media, repo: Repo | None = None) -> None:
        self.media = media
        self.repo = repo

    def record(
        self,
        url: str,
        stops: list[Stop],
        out_dir: Path,
        intro_s: float,
    ) -> RecordingResult:
        """Film the top of the page for `intro_s`, then each stop for as long as it asks."""
        from playwright.sync_api import sync_playwright

        out_dir.mkdir(parents=True, exist_ok=True)
        final = out_dir / "recording.mp4"
        with external_call(self.repo, "playwright", "record") as rec, sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                context = browser.new_context(
                    viewport=VIEWPORT,
                    device_scale_factor=SCALE,
                    locale="en-US",
                    bypass_csp=True,  # sites with a strict CSP refuse our styles otherwise
                )
                page = context.new_page()
                response = page.goto(url, wait_until="domcontentloaded", timeout=NAV_TIMEOUT_MS)
                page.wait_for_timeout(2500)
                rec.status = response.status if response else 0
                clicked = _dismiss_cookies(page)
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
                page.add_style_tag(content=HIDE_CSS)
                page.evaluate(WARM_UP_JS)
                page.wait_for_timeout(800)
                with PageCamera(page, final) as camera:
                    camera.hold(intro_s)
                    timings = self._film_stops(page, camera, stops)
            finally:
                browser.close()
        duration = self.media.duration(final)
        log_event("recorded", url=url, duration_s=round(duration, 2), cookies=clicked)
        return RecordingResult(final, duration, timings)

    def _film_stops(self, page: Any, camera: PageCamera, stops: list[Stop]) -> list[PointTiming]:
        timings: list[PointTiming] = []
        for index, stop in enumerate(stops):
            if camera.now + stop.hold_s > MAX_RECORDING_S:
                break
            start = camera.now
            found = page.evaluate(FIND_TEXT_JS, [stop.target, stop.narration])
            if found:
                camera.scroll_to(found["y"])
                page.locator("[data-reels-bot-target='1']").first.evaluate(SPOTLIGHT_JS)
                camera.hold(min(SPOTLIGHT_S, max(0.0, start + stop.hold_s - camera.now - MIN_DRIFT_S)))
                page.evaluate(SPOTLIGHT_OFF_JS)
            camera.drift(max(MIN_DRIFT_S, start + stop.hold_s - camera.now))
            page.evaluate(CLEAR_JS)
            timings.append(PointTiming(index, round(start, 3), round(camera.now, 3), bool(found and found["matched"])))
        return timings
