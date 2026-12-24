"""Requests that let a person steer the process: videos, ideas, runs and settings."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from http import HTTPStatus
from typing import Any

from reels_bot.config import ConfigError, Settings
from reels_bot.control import (
    STEPS,
    ControlError,
    VideoControl,
    add_idea,
    check_make,
    request_stop,
    set_idea_status,
)
from reels_bot.dashboard.data import DashboardData
from reels_bot.dashboard.jobs import JobRunner
from reels_bot.formats import FORMATS
from reels_bot.ops.killswitch import KillSwitch
from reels_bot.ops.scheduler import to_naive_utc
from reels_bot.ops.settings_edit import read_settings, save_settings

Reply = tuple[dict[str, Any], HTTPStatus]
Body = dict[str, Any]


def _done(message: str, **extra: Any) -> Reply:
    return {"ok": True, "message": message, **extra}, HTTPStatus.OK


def _number(body: Body, name: str) -> int:
    value = body.get(name)
    if type(value) is not int or value < 1:
        raise ValueError(f"{name} must be a number")
    return value


def _flag(body: Body, name: str) -> bool:
    value = body.get(name)
    if not isinstance(value, bool):
        raise ValueError(f"{name} must be true or false")
    return value


def _text(body: Body, name: str) -> str:
    value = body.get(name) or ""
    if not isinstance(value, str):
        raise ValueError(f"{name} must be text")
    return value


class ControlRoutes:
    """`post` and `get` return None for a route that is not theirs."""

    def __init__(self, data: DashboardData, jobs: JobRunner) -> None:
        self.data = data
        self.jobs = jobs
        self._posts: dict[str, Callable[[Body], Reply]] = {
            "/api/video/rebuild": self._rebuild,
            "/api/video/script": self._script,
            "/api/video/approve": self._approve,
            "/api/video/slot": self._slot,
            "/api/video/queue": self._queue,
            "/api/video/publish": self._publish,
            "/api/video/discard": self._discard,
            "/api/ideas/add": self._add_idea,
            "/api/ideas/status": self._idea_status,
            "/api/ideas/make": self._make,
            "/api/run/stop-after": self._stop_after,
            "/api/settings": self._save_settings,
        }

    def get(self, route: str) -> Reply | None:
        if route != "/api/settings":
            return None
        config = self.data.settings.config
        formats = [{"key": f.name, "tools": f.tools, "description": f.description} for f in FORMATS.values()]
        return {
            "settings": read_settings(config),
            "formats": formats,
            "voices": list(config.voice.voices),
        }, HTTPStatus.OK

    def post(self, route: str, body: Body) -> Reply | None:
        handler = self._posts.get(route)
        if handler is None:
            return None
        try:
            return handler(body)
        except ControlError as exc:
            return {"ok": False, "error": str(exc)}, HTTPStatus.CONFLICT
        except (ValueError, ConfigError) as exc:
            return {"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST

    @property
    def _control(self) -> VideoControl:
        return VideoControl(self.data.repo, self.data.settings.config)

    @property
    def _running(self) -> int | None:
        return self.data.running_video_id()

    def _start(self, command: str, options: Body, message: str) -> Reply:
        result = self.jobs.start(command, options)
        if not result.get("ok"):
            return result, HTTPStatus.CONFLICT
        return {**result, "message": message}, HTTPStatus.OK

    # ------------------------------------------------------------------ videos
    def _rebuild(self, body: Body) -> Reply:
        video_id, step = _number(body, "video_id"), _text(body, "step")
        self._control.restart(
            video_id,
            step,
            voice=_text(body, "voice") or None,
            note=_text(body, "note"),
            running_id=self._running,
        )
        label = STEPS[step][1].split(" (")[0].lower()
        return self._start("retry", {"video_ids": [video_id]}, f"Rebuilding video #{video_id} from: {label}.")

    def _script(self, body: Body) -> Reply:
        video_id, script = _number(body, "video_id"), body.get("script")
        if not isinstance(script, dict):
            raise ValueError("script must be an object")
        step = self._control.save_script(video_id, script, running_id=self._running)
        if step is None:
            return _done("Script saved. The video itself did not need to change.", step=None)
        if _flag(body, "rebuild"):
            return self._start("retry", {"video_ids": [video_id]}, f"Script saved. Rebuilding video #{video_id}.")
        return _done("Script saved. Continue the video when you are ready.", step=step)

    def _approve(self, body: Body) -> Reply:
        video_id, approved = _number(body, "video_id"), _flag(body, "approved")
        self._control.approve(video_id, approved, running_id=self._running)
        return _done(f"Video #{video_id} {'approved for posting' if approved else 'is no longer approved'}.")

    def _slot(self, body: Body) -> Reply:
        video_id = _number(body, "video_id")
        when = datetime.fromisoformat(_text(body, "slot_at"))
        if when.tzinfo is None:
            raise ValueError("slot_at needs a time zone")
        self._control.set_slot(video_id, to_naive_utc(when), running_id=self._running)
        return _done(f"Video #{video_id} has a new posting time.")

    def _queue(self, body: Body) -> Reply:
        video_id = _number(body, "video_id")
        self._control.queue_anyway(video_id, self.data.posts_per_day(), running_id=self._running)
        return _done(f"Video #{video_id} is in the queue.")

    def _publish(self, body: Body) -> Reply:
        video_id = _number(body, "video_id")
        self._control.check_publishable(video_id, running_id=self._running)
        if self.data.settings.config.dry_run:
            raise ControlError("Dry Run is on, so nothing can be posted. Switch to Live in System & Safety first.")
        if self.data.killswitch.is_paused():
            raise ControlError("Publishing is paused. Resume it first.")
        return self._start("publish", {"video_id": video_id}, f"Posting video #{video_id}.")

    def _discard(self, body: Body) -> Reply:
        video_id = _number(body, "video_id")
        self._control.discard(video_id, _text(body, "reason"), running_id=self._running)
        return _done(f"Video #{video_id} was removed from the process.")

    # ------------------------------------------------------------------- ideas
    def _add_idea(self, body: Body) -> Reply:
        idea = add_idea(self.data.repo, _text(body, "url"), _text(body, "name"), _text(body, "description"))
        return _done(f"Added {idea.name}.", idea_id=idea.id)

    def _idea_status(self, body: Body) -> Reply:
        idea_id, status = _number(body, "idea_id"), _text(body, "status")
        set_idea_status(self.data.repo, idea_id, status)
        return _done(f"Idea #{idea_id} {'skipped' if status == 'skipped' else 'restored'}.")

    def _make(self, body: Body) -> Reply:
        ids, fmt, voice = body.get("idea_ids"), _text(body, "format"), _text(body, "voice")
        if not isinstance(ids, list) or not all(type(i) is int for i in ids):
            raise ValueError("idea_ids must be a list of numbers")
        check_make(self.data.repo, ids, fmt)
        if voice and voice not in self.data.settings.config.voice.voices:
            raise ControlError("That voice is not in the settings.")
        busy = self.data.progress()["progress"]
        message = "Your video will start after the current run." if busy else "Making your video."
        return self._start("make", {"idea_ids": ids, "format": fmt, "voice": voice}, message)

    # --------------------------------------------------------- run and settings
    def _stop_after(self, body: Body) -> Reply:
        on = _flag(body, "on")
        if on and not self.data.progress()["progress"]:
            raise ControlError("Nothing is running.")
        request_stop(self.data.repo, on)
        return _done("The run will stop after this video." if on else "The run will carry on.")

    def _save_settings(self, body: Body) -> Reply:
        changes = body.get("changes")
        if not isinstance(changes, dict) or not changes:
            raise ValueError("changes must be a non-empty object")
        old = self.data.settings
        config = save_settings(old.paths.root / "config.yaml", changes)
        self.data.settings = Settings(config=config, secrets=old.secrets, paths=old.paths)
        self.data.killswitch = KillSwitch(self.data.repo, config.killswitch, self.data.killswitch.alerter)
        return _done("Settings saved. They apply from the next run.", settings=read_settings(config))
