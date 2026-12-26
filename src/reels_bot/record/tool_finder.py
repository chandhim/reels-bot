"""Looks for a tool on the product's own site that works without an account, and proves it by trying it.

Only tools that work inside the page count: once a page has loaded, nothing can be sent to the site any more.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any
from urllib.parse import urldefrag, urljoin, urlparse

from reels_bot.domains import site_of
from reels_bot.interfaces import PageBlocked, PageSnapshot, ToolTrial
from reels_bot.ops.log import external_call, log_event
from reels_bot.record.browser import limited_browser
from reels_bot.record.fields import (
    BUTTON_MARK,
    FIND_BUTTON_JS,
    FIND_FIELDS_JS,
    leave_field,
    read_results,
    remember,
)
from reels_bot.record.links import anchors
from reels_bot.record.recorder import guarded_context, open_tool

if TYPE_CHECKING:
    from reels_bot.db.repo import Repo

SAMPLE_TEXT = "Write a short, friendly email that welcomes a new customer."
MAX_LINKS = 4
MAX_FIELDS = 2  # tried on one page before moving on
FIND_LIMIT_S = 90.0
OPEN_TIMEOUT_MS = 12_000
CLICK_TIMEOUT_MS = 2000
_TOOL_WORDS = re.compile(
    r"\b(open|try|demo|playground|launch|apps?|tools?|calculators?|generators?|editor|converters?|counter|start|use)\b",
    re.I,
)
_NOT_A_TOOL = re.compile(
    r"log-?in|sign-?(in|up)|register|account|pric(e|ing)|checkout|cart|buy|subscribe|blog|news|docs|documentation|"
    r"privacy|terms|legal|contact|about|careers|support|\.(pdf|zip|exe|dmg|msi|apk)\b",
    re.I,
)
_FAILED = re.compile(
    r"\b(error|failed|invalid|try again|sign in|log in|sign up|limit reached|not a number|nan|"
    r"could ?n.?t|could not|can.?t|cannot|unable|offline|your connection|reload)\b",
    re.I,
)


def tool_links(page: PageSnapshot) -> list[str]:
    """Pages of the same site that sound like a tool, in the order the homepage shows them."""
    base = page.final_url or page.url
    here = urldefrag(base).url.rstrip("/")
    found: list[str] = []
    for href, text in anchors(page.html):
        try:
            url = urldefrag(urljoin(base, href.strip())).url
            parts = urlparse(url)
            same_site = site_of(parts.hostname or "") == site_of(urlparse(base).hostname or "")
        except ValueError:  # a malformed address on the page
            continue
        words = f"{re.sub(r'[/_-]', ' ', parts.path)} {text}"
        if parts.scheme not in ("http", "https") or not same_site or url.rstrip("/") == here:
            continue
        if _TOOL_WORDS.search(words) and not _NOT_A_TOOL.search(f"{parts.path} {text}"):
            found.append(url)
    return list(dict.fromkeys(found))


class PlaywrightToolFinder:
    def __init__(self, repo: Repo | None = None) -> None:
        self.repo = repo

    def find(self, page: PageSnapshot) -> ToolTrial | None:
        """The first tool that gives a result for sample input, on the homepage or one click away."""
        from playwright.sync_api import Error, sync_playwright

        with (
            external_call(self.repo, "playwright", "find_tool"),
            sync_playwright() as pw,
            limited_browser(pw, FIND_LIMIT_S) as browser,
        ):
            for url in [page.final_url or page.url, *tool_links(page)[:MAX_LINKS]]:
                try:
                    trial = self._try_page(browser, url)
                except (Error, PageBlocked) as exc:
                    if not browser.is_connected():
                        raise
                    log_event("tool_page_failed", url=url, error=str(exc)[:200])
                    continue
                if trial:
                    log_event("tool_found", url=url, field=trial.label, results=trial.results)
                    return trial
        return None

    def _try_page(self, browser: Any, url: str) -> ToolTrial | None:
        for n in range(MAX_FIELDS):
            context, guard = guarded_context(browser)  # what was typed into one field must not affect the next
            try:
                page = context.new_page()
                open_tool(page, url, OPEN_TIMEOUT_MS)
                guard.close(silent=page)
                fields = page.evaluate(FIND_FIELDS_JS, [SAMPLE_TEXT, None])
                if n >= len(fields):
                    return None
                trial = self._try_field(page, url, n, fields[n])
            finally:
                context.close()
            if trial or n + 1 >= len(fields):
                return trial
        return None

    def _try_field(self, page: Any, address: str, n: int, field: dict[str, str]) -> ToolTrial | None:
        value, button = field["value"], ""
        remember(page)
        page.locator(f"[data-reels-bot-act='{n}']").first.click(timeout=CLICK_TIMEOUT_MS)
        page.keyboard.press("Control+A")
        page.keyboard.insert_text(value)
        leave_field(page)
        results = read_results(page, value)
        if not results:
            button = page.evaluate(FIND_BUTTON_JS, [n, BUTTON_MARK])
            if not button:
                return None
            page.locator(f"[data-reels-bot-act='{BUTTON_MARK}']").first.click(timeout=CLICK_TIMEOUT_MS)
            results = read_results(page, value)
        if not results or any(_FAILED.search(r) for r in results):
            return None
        if read_results(page, value) != results:  # still counting up, or never the same twice
            return None
        return ToolTrial(address, field["label"], value, button, results)
