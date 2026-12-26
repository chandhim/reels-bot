"""Platform sign-in from Studio, one at a time, on a background thread.

YouTube opens Google's consent page and catches the redirect itself. Instagram and Facebook redirect to an
address that does not load, so the flow waits until the owner pastes that address into the page.
"""

from __future__ import annotations

import queue
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reels_bot.config import Settings
from reels_bot.ops.log import log_event

ANSWER_TIMEOUT_S = 15 * 60
PLATFORMS = {"youtube": "YouTube", "instagram": "Instagram", "facebook": "Facebook"}
_URL = re.compile(r"https://\S+")

Ask = Callable[[str], str]
Flow = Callable[[Ask], None]


class SignInError(ValueError):
    """The sign-in cannot start or take an answer; the message says why."""


@dataclass
class Attempt:
    """One sign-in. A cancelled attempt keeps its own state, so a late reply cannot touch the next one."""

    platform: str = ""
    status: str = "idle"  # idle | working | waiting | done | error
    link: str = ""
    message: str = ""
    answers: queue.Queue[str | None] = field(default_factory=queue.Queue, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {"platform": self.platform, "status": self.status, "link": self.link, "message": self.message}

    def ask(self, prompt: str) -> str:
        match = _URL.search(prompt)
        self.link = match.group(0) if match else ""
        self.message = "Approve access, then paste the address your browser ends up on."
        self.status = "waiting"
        try:
            answer = self.answers.get(timeout=ANSWER_TIMEOUT_S)
        except queue.Empty as exc:
            raise SignInError("Timed out waiting for the pasted address") from exc
        if answer is None:
            raise SignInError("Cancelled")
        self.status = "working"
        self.message = "Saving the sign-in…"
        return answer


class SignIn:
    def __init__(self) -> None:
        self.attempt = Attempt()
        self._lock = threading.Lock()

    def start(self, platform: str, flow: Flow) -> None:
        with self._lock:
            if self.attempt.status in ("working", "waiting"):
                raise SignInError(f"Finish or cancel the {PLATFORMS[self.attempt.platform]} sign-in first")
            self.attempt = Attempt(platform, "working", message="Finish signing in on the page that opened.")
        threading.Thread(target=self._run, args=(self.attempt, flow), daemon=True).start()

    @staticmethod
    def _run(attempt: Attempt, flow: Flow) -> None:
        try:
            flow(attempt.ask)
        except Exception as exc:
            attempt.message = str(exc) or type(exc).__name__
            attempt.status = "error"
            log_event("signin_failed", platform=attempt.platform, error=type(exc).__name__)
            return
        attempt.link = ""
        attempt.message = f"Signed in to {PLATFORMS[attempt.platform]}."
        attempt.status = "done"
        log_event("signin_saved", platform=attempt.platform)

    def answer(self, pasted: str) -> None:
        if self.attempt.status != "waiting":
            raise SignInError("No sign-in is waiting for an address")
        if not pasted.strip().startswith("https://"):
            raise SignInError("Paste the full address from the browser bar, starting with https://")
        self.attempt.answers.put(pasted.strip())

    def cancel(self) -> None:
        self.attempt.answers.put(None)
        self.attempt = Attempt()


def missing_for(settings: Settings, platform: str) -> str:
    """What the owner still has to add before signing in; empty when ready."""
    s = settings.secrets
    if platform == "youtube":
        client = s.youtube_client_secret_path
        return "" if client and Path(client).is_file() else "Add the YouTube client file first."
    if platform == "instagram":
        ready = (s.instagram_app_id or s.meta_app_id) and (s.instagram_app_secret or s.meta_app_secret)
        return "" if ready else "Add the Instagram (or Meta) app ID and secret first."
    if platform == "facebook":
        if not s.meta_app_id or not s.meta_app_secret:
            return "Add the Meta app ID and secret first."
        return "" if settings.config.platforms.facebook.page_id else "Add your Facebook Page ID in Settings first."
    return f"Unknown platform: {platform}"


def build_flow(settings: Settings, platform: str) -> Flow:
    problem = missing_for(settings, platform)
    if problem:
        raise SignInError(problem)

    def flow(ask: Ask) -> None:
        from reels_bot.http import HttpClient
        from reels_bot.ops import meta_auth
        from reels_bot.ops.tokens import TokenStore
        from reels_bot.publish.youtube import auth_youtube

        s, store = settings.secrets, TokenStore(settings.paths.tokens)
        if platform == "youtube":
            auth_youtube(s.youtube_client_secret_path, store)
        elif platform == "instagram":
            app_id, secret = s.instagram_app_id or s.meta_app_id, s.instagram_app_secret or s.meta_app_secret
            meta_auth.auth_instagram(HttpClient(), store, app_id, secret, s.meta_redirect_uri, ask)
        else:
            page_id = settings.config.platforms.facebook.page_id
            meta_auth.auth_facebook(
                HttpClient(), store, s.meta_app_id, s.meta_app_secret, s.meta_redirect_uri, page_id, ask
            )

    return flow
