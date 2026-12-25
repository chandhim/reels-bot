"""Uses the page on camera: plays the product's own demo, opens its tabs, or points along its text.

Only controls that change what the page shows are touched, and nothing can be sent or opened while filming.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from reels_bot.interfaces import Action, Focus
from reels_bot.ops.log import log_event
from reels_bot.record.camera import FPS, HOLD_TICKS, CameraError, PageCamera

DEMO, TAP, POINT, PICTURE = "demo", "tap", "point", "picture"
MOVE_S = 0.55  # the cursor's way to the next thing
LOOK_S = 1.1  # time to see what a tap or a pointer shows
MIN_DEMO_S = 1.5
DEMO_SKIP = 0.2  # demos often open on a title card
DEMO_LOAD_MS = 15_000
SEEK_MS = 1200
MAX_MISSED_FRAMES = 3
DEMO_PATIENCE = 10.0  # filming a demo may take this many times its length before we move on
DEMO_CHANCES = 2  # then it is left alone for the rest of the recording
CONTROL_AT = 0.15  # how far down the screen a control or demo is put, clear of the captions
MAX_TAPS = 3
MOVED_PX = 12  # a control that moved further than this is not tapped
SETTLE_MS = 150
CLOSE_UP = 1.35  # how far the camera goes in on a small control
CLOSE_UP_MARGIN_PX = 30
SLOW_PUSH = 1.035  # the render goes in this much on top (remotion/src/footage.tsx)
CAPTIONS_FROM = 0.45  # captions cover the page below this part of the screen
TAP_CLOSE_UP_S = 0.6  # then the camera pulls back to show what the tap changed
MIN_PICTURE_S, MAX_PICTURE_S = 2.0, 5.0
PICTURE_ZOOM = 1.35  # how far the view goes in while it crosses the picture
SECTION_SCREENS, OPENING_SCREENS = 0.9, 3.0  # how far away a picture may be, in screens
OFF_SCREEN = [-99, -99]
SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}

CURSOR_JS = """
() => {
  const c = document.createElement('div');
  c.id = 'reels-bot-cursor';
  c.innerHTML = '<svg width="38" height="46" viewBox="0 0 19 23"><path d="M1 1v17l4.6-4.3 3 7 3.4-1.5-3-6.8H16z"'
    + ' fill="#fff" stroke="#111" stroke-width="1.6" stroke-linejoin="round"/></svg>';
  Object.assign(c.style, {
    position: 'fixed', left: 0, top: 0, zIndex: 2147483647, pointerEvents: 'none', margin: 0,
    filter: 'drop-shadow(0 3px 5px rgba(0,0,0,.45))', transform: 'translate(-99px,-99px)',
  });
  document.documentElement.appendChild(c);
  window.open = () => null;
}
"""
MOVE_JS = """
([x, y]) => {
  const c = document.getElementById('reels-bot-cursor');
  if (c) c.style.transform = `translate(${x}px,${y}px)`;
}
"""
RIPPLE_JS = """
([x, y]) => {
  const r = document.createElement('div');
  Object.assign(r.style, {
    position: 'fixed', left: x - 34 + 'px', top: y - 34 + 'px', width: '68px', height: '68px', borderRadius: '50%',
    background: 'rgba(255,212,0,.55)', border: '3px solid #ffd400', boxSizing: 'border-box', zIndex: 2147483646,
    pointerEvents: 'none',
  });
  document.documentElement.appendChild(r);
  const grow = r.animate([{transform: 'scale(.25)', opacity: 1}, {transform: 'scale(1)', opacity: 0}], 600);
  grow.onfinish = () => r.remove();
}
"""

# The biggest video with controls to spare: a clip that is too short is decoration, not a demo.
FIND_DEMO_JS = """
async (waitMs) => {
  const shown = [...document.querySelectorAll('video')].filter((v) => {
    const r = v.getBoundingClientRect();
    return r.width >= 240 && r.height >= 120 && r.height < window.innerHeight * 0.75 && v.checkVisibility();
  }).sort((a, b) => b.clientWidth * b.clientHeight - a.clientWidth * a.clientHeight);
  const until = Date.now() + waitMs;
  for (const v of shown.slice(0, 2)) {
    v.muted = true; v.preload = 'auto'; v.removeAttribute('loading');
    if (v.readyState < 2) v.load();
    while (v.readyState < 2 && !v.error && Date.now() < until) await new Promise((r) => setTimeout(r, 100));
    if (v.readyState < 2 || !Number.isFinite(v.duration) || v.duration < 4 || !v.seekable.length) continue;
    v.pause(); v.controls = false; v.setAttribute('data-reels-bot-demo', '1');
    return v.duration;
  }
  return 0;
}
"""
# Lets the demo run on to `t` and stops it there. Jumping to every frame would take many times longer, so it only
# jumps when it is far off.
ADVANCE_DEMO_JS = """
async ([t, waitMs]) => {
  const v = document.querySelector('[data-reels-bot-demo]');
  if (!v) return false;
  const until = Date.now() + waitMs, tick = () => new Promise((r) => setTimeout(r, 5));
  if (Math.abs(v.currentTime - t) > 0.5) {
    v.pause();
    v.currentTime = t;
    while (v.seeking && Date.now() < until) await tick();
  } else if (v.currentTime < t) {
    v.muted = true;
    v.play().catch(() => {});
    while (v.currentTime < t && !v.ended && Date.now() < until) await tick();
    v.pause();
  }
  return !v.seeking && Math.abs(v.currentTime - t) <= 0.5;
}
"""
# Where the demo is on the page, and how far that is from the section being talked about, in screens.
DEMO_PLACE_JS = """
() => {
  const v = document.querySelector('[data-reels-bot-demo]');
  if (!v || !v.checkVisibility()) return null;
  const r = v.getBoundingClientRect(), t = document.querySelector('[data-reels-bot-target]');
  const from = t ? t.getBoundingClientRect().top : window.innerHeight / 2;
  return {top: r.top + window.scrollY, away: Math.abs(r.top + r.height / 2 - from) / window.innerHeight};
}
"""

# The product's own screenshot nearest to the section, big enough to stay sharp when enlarged; each is used once.
# It is laid over the page, clear of the captions, because on a phone-sized page its text is too small to read.
FIND_PICTURE_JS = """
async ([narration, screens]) => {
  const H = window.innerHeight, target = document.querySelector('[data-reels-bot-target]');
  const from = target ? target.getBoundingClientRect().top : 0;
  const words = (s) => (s || '').toLowerCase().split(/[^\\p{L}\\p{N}]+/u).filter((w) => w.length > 3);
  const spoken = words(narration), found = [];
  const decoration = /logo|avatar|icon|badge|portrait|headshot|team|photo|unsplash|pexels/i;
  for (const e of document.querySelectorAll('img')) {
    const r = e.getBoundingClientRect(), shape = e.naturalWidth / (e.naturalHeight || 1);
    if (!e.complete || shape < 1.15 || shape > 2.6) continue;
    if (r.width < 220 || r.height < 100 || !e.checkVisibility({opacityProperty: true})) continue;
    if (e.hasAttribute('data-reels-bot-shown') || e.closest('nav, footer, [role=dialog]')) continue;
    if (decoration.test(`${e.alt} ${e.currentSrc.slice(0, 300)}`)) continue;
    const away = Math.abs(r.top - from) / H;
    if (away > screens) continue;
    found.push({e, away, shape, hits: words(e.alt).filter((w) => spoken.includes(w)).length});
  }
  found.sort((a, b) => b.hits - a.hits || a.away - b.away);
  let best = null, img = null;
  for (const f of found.slice(0, 4)) {
    const full = new Image();  // the page's own copy reports a smaller size when it comes in several resolutions
    full.src = f.e.currentSrc;
    const loaded = full.decode().then(() => true, () => false);
    const ready = await Promise.race([loaded, new Promise((r) => setTimeout(() => r(false), 3000))]);
    if (ready && full.naturalWidth >= 1000) { best = f; img = full; break; }
  }
  if (!best) return false;
  const {e, shape} = best;
  e.setAttribute('data-reels-bot-shown', '1');
  const box = document.createElement('div');
  const width = window.innerWidth * 0.94, height = H * 0.38;
  box.id = 'reels-bot-picture';
  Object.assign(box.style, {
    position: 'fixed', left: '3%', top: '6%', width: width + 'px', height: height + 'px', overflow: 'hidden',
    borderRadius: '14px', background: '#fff', zIndex: 2147483645, pointerEvents: 'none',
    boxShadow: '0 12px 40px rgba(0,0,0,.5), 0 0 0 9999px rgba(10,12,18,.6)',
  });
  const base = Math.max(width, height * shape);
  box.dataset.width = base; box.dataset.height = base / shape;
  Object.assign(img.style, {position: 'absolute', maxWidth: 'none', maxHeight: 'none', margin: 0});
  box.appendChild(img);
  document.documentElement.appendChild(box);
  return true;
}
"""
PLACE_PICTURE_JS = """
([across, zoom]) => {
  const box = document.getElementById('reels-bot-picture');
  if (!box) return;
  const w = box.dataset.width * zoom, h = box.dataset.height * zoom, img = box.firstChild;
  Object.assign(img.style, {
    width: w + 'px', height: h + 'px',
    left: (box.clientWidth - w) * across + 'px', top: (box.clientHeight - h) * across * 0.6 + 'px',
  });
}
"""
DROP_PICTURE_JS = "() => document.getElementById('reels-bot-picture')?.remove()"

# Tabs, closed accordions and toggles near the section. Never forms, links, menus, or anything that sounds like
# an account, a purchase or a deletion.
FIND_CONTROLS_JS = """
([narration, most]) => {
  const H = window.innerHeight, target = document.querySelector('[data-reels-bot-target]');
  const from = target ? target.getBoundingClientRect().top : H / 2;
  const words = (s) => (s || '').toLowerCase().split(/[^\\p{L}\\p{N}]+/u).filter((w) => w.length > 3);
  const spoken = words(narration);
  const mention = (label) => {
    const at = words(label).map((w) => spoken.indexOf(w)).filter((i) => i >= 0);
    return at.length ? Math.min(...at) : spoken.length;
  };
  const risky = new RegExp('\\\\b(' + ['buy', 'pay', 'purchase', 'order', 'upgrade', 'donate', 'unsubscribe', 'publish',
    'confirm', 'deactivate', 'activate', 'enable', 'disable', 'save', 'apply', 'invite', 'follow', 'vote', 'like',
    'signup', 'login', 'logout', 'cart', 'checkout', 'subscribe', 'sign',
    'log[ -]?(in|out|on)', 'register', 'join', 'account', 'delete', 'remove', 'clear', 'reset', 'send', 'post',
    'submit', 'share', 'upload',
    'download', 'install', 'accept', 'agree', 'allow', 'consent', 'cookies?', 'yes', 'no', '18', 'close', 'menu',
    'language', 'theme', 'dark', 'light', 'call', 'book', 'contact', 'chat', 'start', 'connect',
  ].join('|') + ')\\\\b', 'i');
  const lang = document.documentElement.lang;
  if (lang && !/^en/i.test(lang)) return 0;  // the words below are English
  const kinds = {
    tab: '[role=tab]:not([aria-selected=true])',
    fold: 'details:not([open]) > summary, button[aria-expanded=false], [role=button][aria-expanded=false]',
    toggle: 'button[aria-pressed=false], [role=radio][aria-checked=false], [role=switch]',
  };
  const found = [];
  for (const [kind, selector] of Object.entries(kinds)) {
    for (const e of document.querySelectorAll(selector)) {
      const r = e.getBoundingClientRect();
      const label = [e.innerText, e.getAttribute('aria-label'), e.title].filter(Boolean).join(' ').trim();
      const site = e.closest('header') && !e.closest('main, section, article');
      const link = e.closest('a[href]') || e.querySelector('a[href]');
      if (r.width < 20 || r.height < 10 || r.left < 0 || r.right > window.innerWidth || !e.checkVisibility()) continue;
      if (e.disabled || !label || risky.test(label) || link || site) continue;
      if (e.closest('nav, footer, dialog, [role=dialog], [aria-modal=true]')) continue;
      // Any other button inside a form might send it.
      if (e.closest('form') && (kind === 'fold' || e.getAttribute('type') !== 'button')) continue;
      if (e.hasAttribute('aria-haspopup') && e.getAttribute('aria-haspopup') !== 'false') continue;
      const away = Math.abs(r.top - from);
      if (away > H * 0.9) continue;
      found.push({e, kind, away, hits: words(label).filter((w) => spoken.includes(w)).length, top: r.top, label});
    }
  }
  if (!found.length) return 0;
  const best = [...found].sort((a, b) => b.hits - a.hits || a.away - b.away)[0];
  const group = found.filter((f) => f.kind === best.kind && Math.abs(f.top - best.top) < H * 0.4);
  group.sort((a, b) => b.hits - a.hits);
  const chosen = group.slice(0, most).sort((a, b) => mention(a.label) - mention(b.label));
  chosen.forEach((f, i) => f.e.setAttribute('data-reels-bot-act', i));
  return chosen.length;
}
"""

# What the voice mentions in this section, in the order it is mentioned.
FIND_ITEMS_JS = """
([narration, most, lowest]) => {
  const H = window.innerHeight, target = document.querySelector('[data-reels-bot-target]');
  if (!target) return 0;
  const words = (s) => (s || '').toLowerCase().split(/[^\\p{L}\\p{N}]+/u).filter((w) => w.length > 3);
  const spoken = words(narration), from = target.getBoundingClientRect().top;
  const items = [];
  for (const e of document.querySelectorAll('li, h3, h4, p, dt, dd, figure, img, blockquote, pre, button')) {
    const r = e.getBoundingClientRect();
    if (r.width < 60 || r.height < 14 || r.height > H * 0.3 || r.left < 0 || r.right > window.innerWidth) continue;
    if (r.top < from - 4 || r.bottom > H * lowest || !e.checkVisibility()) continue;
    if (e === target || e.contains(target) || target.contains(e)) continue;
    if (e.closest('nav, footer') || items.some((i) => i.e.contains(e) || e.contains(i.e))) continue;
    const have = new Set(words(e.innerText || e.alt));
    const first = spoken.findIndex((w) => have.has(w));
    items.push({e, first: first < 0 ? spoken.length : first, hits: spoken.filter((w) => have.has(w)).length});
  }
  const chosen = [...items].sort((a, b) => b.hits - a.hits).slice(0, most).sort((a, b) => a.first - b.first);
  chosen.forEach((i, n) => i.e.setAttribute('data-reels-bot-act', n));
  return chosen.length;
}
"""
PLACE_JS = """
(n) => {
  const e = document.querySelector(`[data-reels-bot-act="${n}"]`);
  if (!e || !e.checkVisibility()) return null;
  const r = e.getBoundingClientRect();
  const x = r.left + Math.min(r.width / 2, 150), y = r.top + Math.min(r.height / 2, 60);
  const hit = document.elementFromPoint(x, y);
  return {x, y, left: r.left, width: r.width,
    top: r.top + window.scrollY, free: Boolean(hit) && (e.contains(hit) || hit.contains(e))};
}
"""
# Remembers how things were before a tap, so the page can be put back for the next section. In a group where one
# choice replaces another, that is the choice that was on; anything else is simply pressed again.
REMEMBER_JS = """
(n) => {
  const e = document.querySelector(`[data-reels-bot-act="${n}"]`);
  if (!e) return;
  const undo = (window.__reelsBotUndo = window.__reelsBotUndo || []);
  if (!e.matches('[role=tab], [role=radio]')) { undo.push({e, on: false}); return; }
  const group = e.closest('[role=tablist], [role=radiogroup]') || e.parentElement;
  if (undo.some((u) => u.group === group)) return;
  const before = group.querySelector('[aria-selected=true], [aria-checked=true]');
  if (before) undo.push({e: before, on: true, group});
}
"""
UNDO_JS = """
() => {
  const undo = window.__reelsBotUndo || [];
  window.__reelsBotUndo = [];
  const isOn = (e) => (e.matches('summary') ? e.parentElement.open
    : ['aria-expanded', 'aria-pressed', 'aria-checked', 'aria-selected'].some((a) => e.getAttribute(a) === 'true'));
  const changed = undo.filter((u) => u.e.isConnected && isOn(u.e) !== u.on);
  for (const u of changed) if (isOn(u.e) !== u.on) u.e.click();
  return changed.length;
}
"""
OUTLINE_JS = """
(n) => {
  const e = document.querySelector(`[data-reels-bot-act="${n}"]`);
  if (e) (SPOTLIGHT)(e, true);
  return Boolean(e);
}
"""
FORGET_JS = """
() => document.querySelectorAll('[data-reels-bot-act]').forEach((e) => e.removeAttribute('data-reels-bot-act'))
"""


# Sockets opened inside a worker are out of the relay's reach, so the page stops talking to its workers instead.
KEEP_PORTS_JS = """
(() => {
  if (!window.SharedWorker) return;
  const ports = (window.__reelsBotPorts = []);
  window.SharedWorker = class extends window.SharedWorker {
    constructor(...args) { super(...args); ports.push(this.port); }
  };
})()
"""
MUTE_WORKERS_JS = """
() => {
  const mute = () => {};
  Worker.prototype.postMessage = mute;
  if (window.ServiceWorker) ServiceWorker.prototype.postMessage = mute;
  for (const port of window.__reelsBotPorts || []) port.postMessage = mute;
}
"""


def _only_look(route: Any) -> None:
    """Filming must not change anything on the site: nothing is sent, and the page is never left."""
    request = route.request
    try:
        leaves = request.is_navigation_request() and request.frame.parent_frame is None
    except Exception:  # a new window has no frame yet
        leaves = True
    if leaves or request.method not in SAFE_METHODS:
        route.abort("aborted")  # any other reason makes the browser show its error page instead
    else:
        route.continue_()


class SiteGuard:
    """Lets the page load normally; once closed, nothing goes out over its open sockets or background workers."""

    def __init__(self, context: Any) -> None:
        self._context = context
        self._closed = False
        self._silent: list[Any] = []
        context.route_web_socket("**/*", self._relay)
        context.add_init_script(KEEP_PORTS_JS)

    def _relay(self, socket: Any) -> None:
        server = socket.connect_to_server()

        def forward(message: str | bytes) -> None:
            if not self._closed:
                server.send(message)

        socket.on_message(forward)

    def close(self, *pages: Any, silent: Any | None = None) -> None:
        """Nothing is sent from these pages any more. The silent one, where we type, may not even fetch."""
        self._closed = True
        self._silent = [silent] if silent else []
        for page in (*pages, *self._silent):
            page.evaluate(MUTE_WORKERS_JS)
        self._context.route("**/*", self._check)

    def _check(self, route: Any) -> None:
        try:
            typed_into = route.request.frame.page in self._silent
        except Exception:  # a new window has no frame yet
            typed_into = False
        if typed_into:
            route.abort("aborted")
        else:
            _only_look(route)


class Operator:
    """The hand on the mouse while PageCamera films. A page that will not cooperate is filmed without actions."""

    def __init__(self, page: Any, camera: PageCamera, spotlight_js: str) -> None:
        self.page = page
        self.camera = camera
        self.outline_js = OUTLINE_JS.replace("SPOTLIGHT", spotlight_js.strip())
        self.done: list[Action] = []
        self.focus: list[Focus] = []
        self._demo_s = 0.0
        self._demo_at = 0.0
        self._demo_failures = 0
        size = page.viewport_size
        self._width, self._height = float(size["width"]), float(size["height"])
        self._rest = (size["width"] * 0.8, self._height * 0.75)
        self._at = self._rest
        self._try(self._prepare)
        page.evaluate("window.scrollTo({top: 0, behavior: 'instant'})")

    def open(self, seconds: float) -> None:
        """The first shot: the top of the page, then straight to the demo when there is one."""
        end = self.camera.now + seconds
        self.camera.hold(min(seconds, LOOK_S * 0.7))
        self._try(lambda: self._play_demo(end) or self._show_picture("", end, OPENING_SCREENS))
        self.camera.hold(self._left(end))

    def act(self, narration: str, end: float) -> None:
        """Show the section the page is at in use until `end`, by the best means it offers."""
        self._try(lambda: self._act(narration, end))
        self._whole_page()

    def tidy_up(self) -> None:
        """Leave the page as it was, so the next section can be found."""
        self._try(self._put_back)

    def _try(self, action: Callable[[], object]) -> None:
        try:
            action()
        except CameraError:
            raise
        except Exception as exc:
            if self.page.is_closed() or not self.page.context.browser.is_connected():
                raise
            log_event("page_action_failed", error=str(exc)[:300])

    def _prepare(self) -> None:
        self.page.evaluate(CURSOR_JS)
        self._demo_s = float(self.page.evaluate(FIND_DEMO_JS, DEMO_LOAD_MS))
        self._demo_at = self._demo_s * DEMO_SKIP

    def _put_back(self) -> None:
        self._whole_page()
        self._hide_cursor()
        self.page.evaluate(FORGET_JS)
        if self.page.evaluate(UNDO_JS):
            self.page.wait_for_timeout(SETTLE_MS)

    def _hide_cursor(self) -> None:
        self.page.evaluate(MOVE_JS, OFF_SCREEN)
        self._at = self._rest

    def _act(self, narration: str, end: float) -> None:
        place = self.page.evaluate(DEMO_PLACE_JS) if self._demo_s else None
        if place and place["away"] < 1 and self._play_demo(end):
            return
        if self._visit(FIND_CONTROLS_JS, narration, end, TAP):
            return
        if self._play_demo(end):
            return
        self._show_picture(narration, end, SECTION_SCREENS)
        self._visit(FIND_ITEMS_JS, narration, end, POINT)

    def _left(self, end: float) -> float:
        return max(0.0, end - self.camera.now)

    def _play_demo(self, end: float) -> bool:
        """Move the demo on by hand, frame by frame: photos are slower than real time."""
        place = self.page.evaluate(DEMO_PLACE_JS) if self._demo_s else None
        if not place:
            return False
        top = max(0.0, place["top"] - self._height * CONTROL_AT)
        if self._left(end) < self.camera.scroll_seconds(top) + MIN_DEMO_S:
            return False
        self._hide_cursor()
        self.camera.scroll_to(top)
        started = self.camera.now
        give_up = time.monotonic() + self._left(end) * DEMO_PATIENCE
        missed = 0
        while self._left(end) > 0:
            shown = self.page.evaluate(ADVANCE_DEMO_JS, [self._demo_at % max(0.1, self._demo_s - 0.2), SEEK_MS])
            missed = 0 if shown else missed + 1
            if missed >= MAX_MISSED_FRAMES or time.monotonic() > give_up:
                self._demo_failures += 1
                if self._demo_failures >= DEMO_CHANCES:
                    self._demo_s = 0.0
                log_event("demo_too_slow")
                if self.camera.now > started:
                    self._log(DEMO, started)
                return False
            self.camera.shoot(HOLD_TICKS)
            self._demo_at += HOLD_TICKS / FPS
        self._log(DEMO, started)
        return True

    def _show_picture(self, narration: str, end: float, screens: float) -> bool:
        """Move across the product's own screenshot, large enough to read."""
        seconds = min(MAX_PICTURE_S, self._left(end))
        if seconds < MIN_PICTURE_S or not self.page.evaluate(FIND_PICTURE_JS, [narration, screens]):
            return False
        try:
            self._hide_cursor()
            started = self.camera.now

            def place(at: tuple[float, float]) -> None:
                self.page.evaluate(PLACE_PICTURE_JS, list(at))

            place((0.0, 1.0))
            self.camera.move((0.0, 1.0), (1.0, PICTURE_ZOOM), seconds, place)
            self._log(PICTURE, started)
        finally:
            self.page.evaluate(DROP_PICTURE_JS)
        return True

    def _visit(self, find_js: str, narration: str, end: float, kind: str) -> int:
        """Go to each thing found and tap it or outline it, sharing out the time that is left."""
        visited = 0
        count = self.page.evaluate(find_js, [narration, MAX_TAPS, CAPTIONS_FROM])
        for n in range(count):
            until = self.camera.now + self._left(end) / (count - n)
            if self._visit_one(n, kind, min(end, max(until, self.camera.now + MOVE_S + LOOK_S)), end):
                visited += 1
        self._whole_page()
        self.page.evaluate(FORGET_JS)
        return visited

    def _log(self, kind: str, started: float) -> None:
        self.done.append(Action(kind, round(started, 3), round(self.camera.now, 3)))

    def _close_up(self, place: dict[str, Any]) -> None:
        """Go in on this place, but never so far that its text runs out of the picture."""
        zoom = min(CLOSE_UP, self._width / (place["width"] + CLOSE_UP_MARGIN_PX) / SLOW_PUSH)
        if zoom <= 1:
            self._whole_page()
            return
        # The fixed point of the zoom that brings the item to the middle, as far as the page's edges allow.
        middle, total = place["left"] + place["width"] / 2, zoom * SLOW_PUSH
        x = min(1.0, max(0.0, (middle * total - self._width / 2) / (total - 1) / self._width))
        y = place["y"] / self._height
        self.focus.append(Focus(round(self.camera.now, 3), round(x, 4), round(y, 4), round(zoom, 3)))

    def _whole_page(self) -> None:
        if self.focus and self.focus[-1].zoom > 1:
            last = self.focus[-1]
            self.focus.append(Focus(round(self.camera.now, 3), last.x, last.y, 1.0))

    def _visit_one(self, n: int, kind: str, until: float, end: float) -> bool:
        place = self.page.evaluate(PLACE_JS, n)
        if not place:
            return False
        top = max(0.0, place["top"] - self._height * CONTROL_AT)
        scrolls = kind == TAP and not 0.08 < place["y"] / self._height < 0.45
        if self._left(end) < MOVE_S + LOOK_S + (self.camera.scroll_seconds(top) if scrolls else 0.0):
            return False
        if scrolls:
            self.camera.scroll_to(top)
            place = self.page.evaluate(PLACE_JS, n)
        if not place or not place["free"]:
            return False
        self._close_up(place)
        self._move_to(place["x"], place["y"])
        if not self._still_there(n, place):
            return False
        happens = self.camera.now
        if kind == TAP:
            self._tap(n, place["x"], place["y"])
            self.camera.hold(min(TAP_CLOSE_UP_S, self._left(until)))
            self._whole_page()
        else:
            self.page.evaluate(self.outline_js, n)
        self.camera.hold(self._left(until))
        self._log(kind, happens)
        return True

    def _still_there(self, n: int, place: dict[str, Any]) -> bool:
        """Pages move things while the cursor travels; a click must never land on something else."""
        now = self.page.evaluate(PLACE_JS, n)
        return bool(now and now["free"] and abs(now["x"] - place["x"]) + abs(now["y"] - place["y"]) <= MOVED_PX)

    def _move_to(self, x: float, y: float) -> None:
        self.camera.move(self._at, (x, y), MOVE_S, lambda at: self.page.evaluate(MOVE_JS, list(at)))
        self._at = (x, y)
        self.page.mouse.move(x, y)

    def _tap(self, n: int, x: float, y: float) -> None:
        self.page.evaluate(REMEMBER_JS, n)
        self.page.evaluate(RIPPLE_JS, [x, y])
        self.page.mouse.click(x, y)
