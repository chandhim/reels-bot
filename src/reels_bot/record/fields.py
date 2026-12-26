"""Browser code for working a tool that runs on the page itself: its input, and what changes after using it."""

from __future__ import annotations

from typing import Any

BUTTON_MARK, RESULT_MARK = 50, 60
SETTLE_MS = 900  # time for a page to work out its result
MAX_RESULTS = 4

# Marks each input that is safe to fill with a number or a sample text and returns what to type into it.
# Inputs without a label, and anything that could be about a person, an account or a payment, are left out.
FIND_FIELDS_JS = """
([sampleText, wanted]) => {
  const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
  const personal = new RegExp(['mail', 'phone', 'mobile', 'pass', 'card', 'cvc', 'iban', 'ssn', 'birth', 'address',
    'account', 'routing', 'social', '\\\\bpin\\\\b', 'tax.?(id|number)', 'licen[cs]e',
    '(access|auth|api|bearer|bot|personal).?token', 'secret', 'api.?key', 'coupon', 'promo', 'search', 'find',
    'filter', 'url', 'website', 'domain', 'login', 'username', 'nick', '\\\\bage\\\\b', 'message', 'comment',
    '\\\\b(first|last|full|your|user)?.?name\\\\b', 'contact', 'zip', 'postal', 'code\\\\b', 'otp'].join('|'), 'i');
  document.querySelectorAll('[data-reels-bot-act]').forEach((e) => e.removeAttribute('data-reels-bot-act'));
  const usable = [];
  for (const e of document.querySelectorAll('input, textarea')) {
    const r = e.getBoundingClientRect(), area = e.tagName === 'TEXTAREA';
    const own = e.labels && e.labels[0] && e.labels[0].innerText;
    const label = clean(own || e.ariaLabel || e.placeholder).slice(0, 60);
    const numeric = e.type === 'number' || /numeric|decimal/.test(e.inputMode)
      || (e.type === 'text' && /^[\\d.,]+$/.test(e.value || e.placeholder));
    if (!(area || (numeric && ['number', 'text'].includes(e.type)))) continue;
    if (r.width < 60 || r.height < 16 || r.left < 0 || r.right > window.innerWidth || !e.checkVisibility()) continue;
    if (e.disabled || e.readOnly || !label || personal.test([label, e.name, e.id, e.autocomplete].join(' '))) continue;
    if (e.closest('nav, footer, dialog, [role=dialog], [role=search]')) continue;
    const form = e.closest('form');
    if (form && form.querySelector('[type=email], [type=password], [type=tel], [autocomplete*=cc-]')) continue;
    usable.push({e, area, label});
  }
  const found = [];
  for (const {e, area, label} of usable) {
    if (usable.filter((u) => u.label === label).length > 1) continue;  // which one is meant is not clear
    if (wanted && label !== wanted) continue;
    let value = sampleText;
    if (!area) {
      const now = parseFloat((e.value || e.placeholder).replace(/,/g, ''));
      const low = e.min === '' ? 0 : Number(e.min), high = e.max === '' ? Infinity : Number(e.max);
      const top = /%|percent|rate|share/i.test(label) ? Math.min(high, 100) : high;
      let next = now > 0 ? now * 2 : 100;
      if (next > top) next = now > 0 && now / 2 >= low ? now / 2 : top;
      next = Math.max(low, next);
      value = String(Number.isInteger(now) || !now ? Math.round(next) : Math.round(next * 10) / 10);
    }
    e.setAttribute('data-reels-bot-act', found.length);
    found.push({label, value});
  }
  return found;
}
"""

# A button that only starts the tool. The page can send nothing while this is tried.
FIND_BUTTON_JS = """
([fieldMark, n]) => {
  const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
  const starts = /^(calculate|compute|count|convert|generate|format|analy[sz]e|compare|preview|run|check)( it| now)?$/i;
  const field = document.querySelector(`[data-reels-bot-act="${fieldMark}"]`);
  const buttons = [...document.querySelectorAll('button')].filter((b) => starts.test(clean(b.innerText))
    && !b.disabled && b.checkVisibility() && !b.closest('nav, footer, header, dialog'));
  const place = (e) => e.getBoundingClientRect().top;
  buttons.sort((a, b) => Math.abs(place(a) - place(field || a)) - Math.abs(place(b) - place(field || b)));
  if (!buttons.length) return '';
  buttons[0].setAttribute('data-reels-bot-act', n);
  return clean(buttons[0].innerText);
}
"""

# Remembers every piece of text on the page. Called a second time without anything being done in between, it notes
# which pieces change by themselves, such as clocks and animations.
READ_JS = """
(again) => {
  const read = () => {
    const seen = new Map();
    const walk = (e, path) => {
      if (/^(SCRIPT|STYLE|NOSCRIPT|SELECT|TEXTAREA|SVG|LABEL)$/i.test(e.tagName) || !e.checkVisibility()) return;
      let own = [...e.childNodes].filter((c) => c.nodeType === 3).map((c) => c.data).join(' ');
      if (e.tagName === 'INPUT' && e.readOnly) own = e.value;
      own = own.replace(/\\s+/g, ' ').trim();
      if (own) seen.set(path, {e, own});
      [...e.children].forEach((c, i) => walk(c, path + '/' + i));
    };
    walk(document.body, '');
    return seen;
  };
  const now = read();
  if (again) {
    window.__reelsBotRestless = new Set([...now].filter(([p, t]) => {
      const was = window.__reelsBotRead.get(p);
      return !was || was.own !== t.own;
    }).map(([p]) => p));
  } else window.__reelsBotRestless = new Set();
  window.__reelsBotRead = now;
  window.__reelsBotReader = read;
  return now.size;
}
"""

# What the page shows now that it did not show before, the biggest first, each with the words next to it.
RESULTS_JS = """
([typed, most, firstMark]) => {
  const clean = (s) => (s || '').replace(/\\s+/g, ' ').trim();
  const digits = (s) => s.replace(/\\D/g, '');
  const changed = [];
  for (const [path, {e, own}] of window.__reelsBotReader()) {
    const was = window.__reelsBotRead.get(path);
    if ((was && was.own === own) || window.__reelsBotRestless.has(path)) continue;
    if (own === typed || (digits(own) === digits(typed) && digits(own))) continue;  // only repeats the input
    if (!/\\d/.test(own) && own.split(' ').length < 3) continue;
    const r = e.getBoundingClientRect();
    if (r.width < 4 || r.left < 0 || r.left > window.innerWidth) continue;
    let whole = e;
    while (whole.parentElement && whole.parentElement !== document.body
      && !whole.parentElement.querySelector('input:not([readonly]), textarea, select')
      && clean(whole.parentElement.innerText).length <= 90) whole = whole.parentElement;
    const size = parseFloat(getComputedStyle(e).fontSize);
    changed.push({whole, text: clean(whole.innerText || own).slice(0, 160), size});
  }
  changed.sort((a, b) => b.size - a.size);
  const results = [];
  for (const c of changed) {
    if (results.length >= most || results.includes(c.text)) continue;
    c.whole.setAttribute('data-reels-bot-act', firstMark + results.length);
    results.push(c.text);
  }
  return results;
}
"""


def remember(page: Any) -> None:
    """Note what the page shows, and which parts change without anyone touching it."""
    page.evaluate(READ_JS, False)
    page.wait_for_timeout(SETTLE_MS)
    page.evaluate(READ_JS, True)


def leave_field(page: Any) -> None:
    """Many tools only work out their result when the input is left."""
    page.evaluate("() => document.activeElement && document.activeElement.blur()")


def read_results(page: Any, typed: str) -> list[str]:
    page.wait_for_timeout(SETTLE_MS)
    return [str(r) for r in page.evaluate(RESULTS_JS, [typed, MAX_RESULTS, RESULT_MARK])]
