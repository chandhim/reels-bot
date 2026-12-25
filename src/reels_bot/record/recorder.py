"""Screen recording of a tool's homepage with Playwright (FR-SCR-1, FR-REC-1..5)."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlparse

from reels_bot.domains import site_of
from reels_bot.interfaces import (
    Media,
    PageBlocked,
    PageSnapshot,
    PointTiming,
    RecordingResult,
    Stop,
    ToolNotShown,
    ToolTrial,
)
from reels_bot.ops.log import external_call, log_event
from reels_bot.record.actions import Operator, SiteGuard
from reels_bot.record.browser import limited_browser
from reels_bot.record.camera import CameraError, PageCamera
from reels_bot.record.detect import blocked_reason
from reels_bot.record.tool_user import ToolUser

if TYPE_CHECKING:
    from playwright._impl._api_structures import ViewportSize

    from reels_bot.db.repo import Repo

SCALE = 2
VIEWPORT: ViewportSize = {"width": 540, "height": 960}  # portrait; photographed at 2x, so 1080x1920
NAV_TIMEOUT_MS = 30_000
LOAD_MS = 2500
PAGE_LIMIT_S = 90.0  # reading one page, from opening the browser to closing it
RECORD_LIMIT_S = 600.0  # filming one page; every frame is photographed, so it is slower than real time
MAX_RECORDING_S = 60.0
MIN_DRIFT_S = 0.5
SPOTLIGHT_S = 1.4  # how long the section stays outlined before it is shown in use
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
(target, exact) => {
  // Outline the whole section the phrase belongs to, as long as it stays a clear part of the screen.
  let el = target;
  while (!exact && el.parentElement && el.parentElement.getBoundingClientRect().height <= window.innerHeight * 0.38) {
    el = el.parentElement;
  }
  const r = el.getBoundingClientRect(), pad = 10;
  const old = document.getElementById('reels-bot-spotlight'), box = old || document.createElement('div');
  box.id = 'reels-bot-spotlight';
  const left = Math.max(6, r.left - pad), right = Math.min(window.innerWidth - 6, r.right + pad);
  Object.assign(box.style, {
    position: 'absolute', left: left + window.scrollX + 'px', top: r.top + window.scrollY - pad + 'px',
    width: right - left + 'px', height: r.height + 2 * pad + 'px', boxSizing: 'border-box',
    border: '4px solid #ffd400', borderRadius: '14px', boxShadow: `0 0 0 9999px rgba(0,0,0,${exact ? 0.06 : 0.32})`,
    zIndex: 2147483647, pointerEvents: 'none', opacity: old ? 1 : 0, transition: 'all 0.35s ease',
  });
  if (!old) document.documentElement.appendChild(box);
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

# Chat bubbles and notice bars float over the lower half of the page, some only after a while. They are only made
# invisible: nothing is pressed or agreed to.
CLEAR_VIEW_JS = """
() => {
  const W = window.innerWidth, H = window.innerHeight;
  const clear = () => {
    for (const x of [0.08, 0.5, 0.92]) for (const y of [0.7, 0.85, 0.93, 0.98]) {
      for (const hit of document.elementsFromPoint(W * x, H * y)) {
        for (let e = hit; e && e !== document.body && e !== document.documentElement; e = e.parentElement) {
          if (getComputedStyle(e).position !== 'fixed') continue;
          const r = e.getBoundingClientRect();
          if (r.top > H * 0.5) e.style.setProperty('visibility', 'hidden', 'important');
          break;
        }
      }
    }
  };
  clear();
  setInterval(clear, 700);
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
            if not frame.url:
                continue  # a lazy frame that has not loaded yet: looking inside it would wait forever
            try:
                loc = frame.get_by_role("button", name=pattern).first
                if loc.count() and loc.is_visible():
                    loc.click(timeout=2000)
                    return pattern.pattern
            except Exception:
                continue
    return None


def open_page(page: Any, url: str, timeout_ms: int = NAV_TIMEOUT_MS, load_ms: int = LOAD_MS) -> tuple[int, str | None]:
    """Open a page and close its cookie notice; returns the HTTP status and which notice button was pressed."""
    response = page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
    page.wait_for_timeout(load_ms)
    return (response.status if response else 0), _dismiss_cookies(page)


def _prepare(page: Any) -> None:
    page.add_style_tag(content=HIDE_CSS)
    page.evaluate(WARM_UP_JS)
    page.wait_for_timeout(800)
    page.evaluate(CLEAR_VIEW_JS)


def open_tool(page: Any, url: str, timeout_ms: int = NAV_TIMEOUT_MS) -> None:
    """Open a page of the product's own site to use a tool there; anything else is refused."""
    status, _ = open_page(page, url, timeout_ms)
    if site_of(urlparse(page.url).hostname or "") != site_of(urlparse(url).hostname or ""):
        raise PageBlocked("the page leads to another site")
    reason = blocked_reason(PageSnapshot(url, page.url, status, page.inner_text("body"), page.content()))
    if reason:
        raise PageBlocked(reason)
    _prepare(page)


def guarded_context(browser: Any) -> tuple[Any, SiteGuard]:
    context = browser.new_context(
        viewport=VIEWPORT,
        device_scale_factor=SCALE,
        locale="en-US",
        bypass_csp=True,  # sites with a strict CSP refuse our styles otherwise
        service_workers="block",  # their requests would go around SiteGuard
    )
    return context, SiteGuard(context)


@contextmanager
def tool_problems(page: Any) -> Iterator[None]:
    """Whatever goes wrong with the tool's page only costs the tool, never the video."""
    try:
        yield
    except (CameraError, ToolNotShown):
        raise
    except Exception as exc:
        browser = page.context.browser
        if browser is None or not browser.is_connected():
            raise
        raise ToolNotShown(str(exc)[:200]) from exc


class PlaywrightPages:
    """PageLoader: loads a page and returns its readable text (FR-SCR-1)."""

    def __init__(self, repo: Repo | None = None) -> None:
        self.repo = repo

    def load(self, url: str) -> PageSnapshot:
        from playwright.sync_api import sync_playwright

        with (
            external_call(self.repo, "playwright", "load_page") as rec,
            sync_playwright() as pw,
            limited_browser(pw, PAGE_LIMIT_S) as browser,
        ):
            context = browser.new_context(viewport=VIEWPORT, device_scale_factor=SCALE, locale="en-US")
            page = context.new_page()
            rec.status, _ = open_page(page, url)
            status = rec.status
            text = readable_text(page.inner_text("body"))
            return PageSnapshot(url, page.url, status, text, page.content(), page.title())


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
        with (
            external_call(self.repo, "playwright", "record") as rec,
            sync_playwright() as pw,
            limited_browser(pw, RECORD_LIMIT_S) as browser,
        ):
            context, guard = guarded_context(browser)
            page = context.new_page()
            rec.status, clicked = open_page(page, url)
            snapshot = PageSnapshot(url, page.url, rec.status, page.inner_text("body"), page.content())
            reason = blocked_reason(snapshot)
            if reason:
                raise PageBlocked(reason)  # FR-REC-4: never try to bypass
            _prepare(page)
            tool_page = self._open_tool(context, stops)
            guard.close(page, silent=tool_page)
            with PageCamera(page, final) as camera:
                operator = Operator(page, camera, SPOTLIGHT_JS)
                tool = None
                if tool_page:
                    with tool_problems(tool_page):
                        tool = ToolUser(tool_page, camera, SPOTLIGHT_JS)
                page.bring_to_front()
                operator.open(intro_s)
                timings = self._film_stops(page, camera, operator, stops, tool)
        duration = self.media.duration(final)
        hands = [operator, tool] if tool else [operator]
        events = sorted((e for hand in hands for e in hand.done), key=lambda e: e.start_s)
        focus = sorted((f for hand in hands for f in hand.focus), key=lambda f: f.at_s)
        log_event("recorded", url=url, duration_s=round(duration, 2), cookies=clicked, actions=[e.kind for e in events])
        return RecordingResult(final, duration, timings, events, focus)

    def _open_tool(self, context: Any, stops: list[Stop]) -> Any | None:
        """The tool waits in a tab of its own, so the homepage stays as it is."""
        trial = next((s.trial for s in stops if s.trial), None)
        if trial is None:
            return None
        page = context.new_page()
        with tool_problems(page):
            open_tool(page, trial.url)
        return page

    def _use_tool(self, camera: PageCamera, tool: ToolUser, trial: ToolTrial, end: float) -> None:
        home = camera.page
        with tool_problems(tool.page):
            camera.page = tool.page
            tool.page.bring_to_front()
            tool.use(trial, end)
            camera.page = home
            home.bring_to_front()

    def _film_stops(
        self, page: Any, camera: PageCamera, operator: Operator, stops: list[Stop], tool: ToolUser | None
    ) -> list[PointTiming]:
        timings: list[PointTiming] = []
        for index, stop in enumerate(stops):
            if camera.now + stop.hold_s > MAX_RECORDING_S:
                if any(s.trial for s in stops[index:]):
                    raise ToolNotShown("no time left for the tool")
                break
            start = camera.now
            if stop.trial and tool:
                self._use_tool(camera, tool, stop.trial, start + stop.hold_s)
                timings.append(PointTiming(index, round(start, 3), round(camera.now, 3), True))
                continue
            found = page.evaluate(FIND_TEXT_JS, [stop.target, stop.narration])
            if found:
                camera.scroll_to(found["y"])
                page.locator("[data-reels-bot-target='1']").first.evaluate(SPOTLIGHT_JS)
                camera.hold(min(SPOTLIGHT_S, max(0.0, start + stop.hold_s - camera.now - MIN_DRIFT_S)))
                page.evaluate(SPOTLIGHT_OFF_JS)
                operator.act(stop.narration, start + stop.hold_s - MIN_DRIFT_S)
            camera.drift(max(MIN_DRIFT_S, start + stop.hold_s - camera.now))
            page.evaluate(CLEAR_JS)
            operator.tidy_up()
            timings.append(PointTiming(index, round(start, 3), round(camera.now, 3), bool(found and found["matched"])))
        return timings
