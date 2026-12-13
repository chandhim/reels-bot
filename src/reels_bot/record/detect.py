"""Detect pages we must not record: login walls, CAPTCHAs / bot checks, blank pages (FR-IDEA-3, FR-REC-4).

Detection only. reels-bot never tries to bypass a CAPTCHA or bot check.
"""

from __future__ import annotations

import re
from urllib.parse import urlparse

from reels_bot.interfaces import PageSnapshot

MIN_WORDS = 40

_CAPTCHA_HTML = re.compile(
    r"g-recaptcha|recaptcha/api|h-captcha|hcaptcha\.com|cf-turnstile|challenges\.cloudflare\.com|cf-chl-|"
    r"captcha-delivery|arkoselabs|funcaptcha|px-captcha|perimeterx",
    re.I,
)
_CAPTCHA_TEXT = re.compile(
    r"verify (that )?you are (a )?human|are you a robot|i'?m not a robot|checking (if the site connection is secure|"
    r"your browser)|press (and|&) hold|complete the security check|unusual traffic|bot (check|detection)|"
    r"enable javascript and cookies to continue|just a moment\.\.\.",
    re.I,
)
_LOGIN_PATH = re.compile(
    r"/(login|log-in|signin|sign-in|auth|account/login|users/sign_in|session)(/|$|\?)", re.I
)
_LOGIN_TEXT = re.compile(
    r"\b(sign in|log in|login|sign up to continue|create an account to continue)\b", re.I
)
_PASSWORD_INPUT = re.compile(r"<input[^>]+type=[\"']?password", re.I)


def word_total(text: str) -> int:
    return len(re.findall(r"\w+", text))


def blocked_reason(page: PageSnapshot) -> str | None:
    """Return why the page can't be used, or None if it's fine."""
    if page.status >= 400:
        return f"homepage returned HTTP {page.status}"
    if _CAPTCHA_HTML.search(page.html) or _CAPTCHA_TEXT.search(page.text[:3000]):
        return "captcha or bot check"
    words = word_total(page.text)
    path = urlparse(page.final_url or page.url).path
    if _LOGIN_PATH.search(path):
        return "login required"
    if _PASSWORD_INPUT.search(page.html) and _LOGIN_TEXT.search(page.text) and words < 250:
        return "login required"
    if words < MIN_WORDS:
        return "page is mostly blank"
    return None
