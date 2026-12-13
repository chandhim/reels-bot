"""Kill switch (FR-KILL-1..4)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from reels_bot.config import KillSwitchConfig
from reels_bot.db.models import utcnow
from reels_bot.db.repo import Repo
from reels_bot.interfaces import Alerter
from reels_bot.ops.log import log_event

PAUSE_KEY = "pause"
EVENTS_KEY = "killswitch_events"
TEMPORARY_PAUSE_HOURS = 24
PAUSED_QUEUE_LIMIT = 5  # FR-KILL-2
PERMANENT_KINDS = {"policy", "account"}


@dataclass(frozen=True)
class PauseState:
    paused: bool
    kind: str = ""
    reason: str = ""
    since: str = ""
    until: str | None = None


class KillSwitch:
    def __init__(
        self, repo: Repo, config: KillSwitchConfig, alerter: Alerter, clock: Callable[[], datetime] = utcnow
    ) -> None:
        self.repo = repo
        self.config = config
        self.alerter = alerter
        self.clock = clock

    def state(self, now: datetime | None = None) -> PauseState:
        """Current pause state. Temporary pauses lift by themselves after 24 hours (FR-KILL-3)."""
        now = now or self.clock()
        raw = self.repo.kv_get(PAUSE_KEY)
        if not raw:
            return PauseState(False)
        state = PauseState(True, raw.get("kind", ""), raw.get("reason", ""), raw.get("since", ""), raw.get("until"))
        if state.until and now >= datetime.fromisoformat(state.until):
            self.repo.kv_set(PAUSE_KEY, None)
            log_event("pause_lifted", kind=state.kind, reason=state.reason, auto=True)
            return PauseState(False)
        return state

    def is_paused(self, now: datetime | None = None) -> bool:
        return self.state(now).paused

    def pause(self, kind: str, reason: str, now: datetime | None = None) -> None:
        """FR-KILL-2..4: set the flag, log, alert. Policy/account pauses stay until `reels-bot resume`."""
        now = now or self.clock()
        current = self.state(now)
        permanent = kind in PERMANENT_KINDS
        if current.paused and current.kind in PERMANENT_KINDS and not permanent:
            return  # never downgrade a permanent pause
        until = None if permanent else (now + timedelta(hours=TEMPORARY_PAUSE_HOURS)).isoformat()
        self.repo.kv_set(PAUSE_KEY, {"kind": kind, "reason": reason, "since": now.isoformat(), "until": until})
        self.repo.kv_push_recent(EVENTS_KEY, {"at": now.isoformat(), "kind": kind, "reason": reason}, keep=100)
        log_event("publishing_paused", kind=kind, reason=reason, until=until)
        lift = "until you run `reels-bot resume`" if permanent else "for 24 hours"
        self.alerter.send(f"reels-bot paused publishing {lift}.\nReason ({kind}): {reason}")

    def resume(self) -> bool:
        was = self.repo.kv_get(PAUSE_KEY)
        self.repo.kv_set(PAUSE_KEY, None)
        if was:
            log_event("pause_lifted", kind=was.get("kind"), reason=was.get("reason"), auto=False)
        return bool(was)

    def last_event_at(self) -> datetime | None:
        events = self.repo.kv_get(EVENTS_KEY, [])
        return datetime.fromisoformat(events[-1]["at"]) if events else None

    # ---- triggers (FR-KILL-1) ----
    def on_publish_error(self, platform: str, kind: str, message: str) -> None:
        if kind in PERMANENT_KINDS:
            self.pause(kind, f"{platform}: {message}")

    def check_consecutive_failures(self) -> None:
        limit = self.config.max_consecutive_failures
        attempts = self.repo.latest_publish_attempts(limit)
        if len(attempts) >= limit and all(p.status == "failed" for p in attempts):
            self.pause("failures", f"{limit} publishes in a row failed")

    def check_views_drop(self, now: datetime | None = None) -> None:
        now = now or self.clock()
        recent = self.repo.views_between(now - timedelta(days=7), now)
        before = self.repo.views_between(now - timedelta(days=14), now - timedelta(days=7))
        if before <= 0:
            return
        drop = (before - recent) / before * 100
        if drop > self.config.views_drop_pct:
            self.pause("views_drop", f"views fell {drop:.0f}% week over week ({before} -> {recent})", now=now)
