"""A Chromium browser that cannot hang a run: it is stopped when its time is up."""

from __future__ import annotations

import contextlib
import threading
from collections.abc import Iterator
from typing import Any

from reels_bot.ops.proc import kill_pid_tree


class PageTimeout(RuntimeError):
    """A web page kept the browser busy for longer than it is allowed to."""


def _browser_pid(browser: Any) -> int:
    processes = browser.new_browser_cdp_session().send("SystemInfo.getProcessInfo")["processInfo"]
    return next(int(p["id"]) for p in processes if p["type"] == "browser")


@contextlib.contextmanager
def limited_browser(playwright: Any, limit_s: float) -> Iterator[Any]:
    """Launch Chromium and close it afterwards; raise PageTimeout if the work inside takes over `limit_s`.

    Several Playwright calls have no timeout of their own and a page can block them forever. They cannot be
    interrupted, but they do fail once the browser is gone, so a timer stops the browser.
    """
    browser = playwright.chromium.launch()
    pid = _browser_pid(browser)
    expired = threading.Event()

    def stop() -> None:
        expired.set()
        kill_pid_tree(pid)  # the frozen page runs in a child process, which would outlive the browser

    timer = threading.Timer(limit_s, stop)
    timer.daemon = True
    timer.start()
    try:
        try:
            yield browser
        finally:
            browser.close()
    except Exception as exc:
        if expired.is_set():
            raise PageTimeout(f"the page took longer than {limit_s:.0f} seconds") from exc
        raise
    finally:
        timer.cancel()
