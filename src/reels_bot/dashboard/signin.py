"""Platform sign-in from the dashboard, one at a time, on a background thread.

YouTube opens Google's consent page and catches the redirect itself. Instagram and Facebook redirect to an
address that does not load, so the flow pauses at `ask` until the owner pastes that address into the page.
"""

from __future__ import annotations

import queue
import re
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from reels_bot.ops.log import log_event

ANSWER_TIMEOUT_S = 15 * 60
PLATFORMS = ("youtube", "instagram", "facebook")
_URL = re.compile(r"https://\S+")

Ask = Callable[[str], str]
Flow = Callable[[Ask], None]


class SignInError(ValueError):
    """The sign-in cannot start or take an answer; the message says why."""


@dataclass
class SignInState:
    platform: str = ""
    status: str = "idle"  # idle | working | waiting | done | error
    link: str = ""
    message: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"platform": self.platform, "status": self.status, "link": self.link, "message": self.message}


class SignIn:
    def __init__(self) -> None:
        self.state = SignInState()
        self._answers: queue.Queue[str | None] = queue.Queue()
        self._lock = threading.Lock()

    def start(self, platform: str, flow: Flow) -> SignInState:
        if platform not in PLATFORMS:
            raise SignInError(f"Unknown platform: {platform}")
        with self._lock:
            if self.state.status in ("working", "waiting"):
                raise SignInError(f"Finish or cancel the {self.state.platform} sign-in first")
            self.state = SignInState(platform, "working", message="Opening the sign-in page…")
            self._answers = queue.Queue()
        threading.Thread(target=self._run, args=(platform, flow), daemon=True).start()
        return self.state

    def _ask(self, prompt: str) -> str:
        match = _URL.search(prompt)
        self.state.link = match.group(0) if match else ""
        self.state.status = "waiting"
        self.state.message = "Approve access, then paste the address your browser ends up on."
        try:
            answer = self._answers.get(timeout=ANSWER_TIMEOUT_S)
        except queue.Empty as exc:
            raise SignInError("Timed out waiting for the pasted address") from exc
        if answer is None:
            raise SignInError("Cancelled")
        self.state.status = "working"
        self.state.message = "Saving the sign-in…"
        return answer

    def _run(self, platform: str, flow: Flow) -> None:
        try:
            flow(self._ask)
        except Exception as exc:
            self.state.status = "error"
            self.state.message = str(exc) or type(exc).__name__
            log_event("dashboard_signin_failed", platform=platform, error=type(exc).__name__)
            return
        self.state.status = "done"
        self.state.link = ""
        self.state.message = "Signed in and saved."
        log_event("dashboard_signin_saved", platform=platform)

    def answer(self, pasted: str) -> None:
        if self.state.status != "waiting":
            raise SignInError("No sign-in is waiting for an address")
        if not pasted.strip():
            raise SignInError("Paste the full address from the browser bar")
        self._answers.put(pasted.strip())

    def cancel(self) -> None:
        if self.state.status == "waiting":
            self._answers.put(None)
        elif self.state.status != "working":
            self.state = SignInState()
