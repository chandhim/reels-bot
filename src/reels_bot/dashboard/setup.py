"""Requests that replace the command line for setup: keys, sign-in, the schedule and TikTok uploads."""

from __future__ import annotations

import json
from collections.abc import Callable
from http import HTTPStatus
from pathlib import Path
from typing import Any

from reels_bot.config import Settings, load_secrets
from reels_bot.control import ControlError
from reels_bot.dashboard.controls import Body, Reply, _done, _flag, _number, _text
from reels_bot.dashboard.data import DashboardData
from reels_bot.dashboard.schedule import switch_schedule
from reels_bot.dashboard.signin import PLATFORMS, SignIn, SignInError, build_flow, missing_for
from reels_bot.db.models import utcnow
from reels_bot.ideas.score import affiliate_for
from reels_bot.ops.env_edit import EnvError, env_summary, save_youtube_client, write_env
from reels_bot.ops.log import log_event
from reels_bot.ops.tokens import TokenStore
from reels_bot.publish import tiktok
from reels_bot.publish.hashtags import brands, final_hashtags, with_products
from reels_bot.qa.checks import DISCLOSURE
from reels_bot.script.writer import Script

MAX_CLIENT_JSON = 20_000


class SetupRoutes:
    """Same contract as ControlRoutes: None for a route that is not ours."""

    def __init__(
        self,
        data: DashboardData,
        *,
        reveal: Callable[[Path], None] = tiktok.reveal_in_folder,
        switch: Callable[[Path, bool, str], None] = switch_schedule,
    ) -> None:
        self.data = data
        self.signin = SignIn()
        self._reveal = reveal
        self._switch = switch
        self._posts: dict[str, Callable[[Body], Reply]] = {
            "/api/setup/keys": self._save_keys,
            "/api/setup/youtube-client": self._youtube_client,
            "/api/setup/signin": self._start_signin,
            "/api/setup/signin-answer": self._answer,
            "/api/setup/signin-cancel": self._cancel,
            "/api/setup/schedule": self._schedule,
            "/api/tiktok/kit": self._tiktok_kit,
            "/api/tiktok/done": self._tiktok_done,
        }

    @property
    def _env_path(self) -> Path:
        return self.data.settings.paths.root / ".env"

    def get(self, route: str) -> Reply | None:
        return (self._summary(), HTTPStatus.OK) if route == "/api/setup" else None

    def post(self, route: str, body: Body) -> Reply | None:
        handler = self._posts.get(route)
        if handler is None:
            return None
        try:
            return handler(body)
        except (ControlError, SignInError) as exc:
            return {"ok": False, "error": str(exc)}, HTTPStatus.CONFLICT
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}, HTTPStatus.BAD_REQUEST

    # -------------------------------------------------------------------- keys
    def _summary(self) -> dict[str, Any]:
        settings = self.data.settings
        store = TokenStore(settings.paths.tokens)
        client = settings.secrets.youtube_client_secret_path
        return {
            "keys": env_summary(self._env_path),
            "youtube_client": bool(client) and Path(client).is_file(),
            "accounts": [
                {
                    "platform": name,
                    "label": label,
                    "signed_in": store.exists(name),
                    "missing": missing_for(settings, name),
                }
                for name, label in PLATFORMS.items()
            ],
            "signin": self.signin.attempt.to_dict(),
        }

    def _reload(self) -> None:
        old = self.data.settings
        self.data.settings = Settings(config=old.config, secrets=load_secrets(self._env_path), paths=old.paths)

    def _save_keys(self, body: Body) -> Reply:
        values = body.get("values")
        if not isinstance(values, dict) or not values or not all(isinstance(v, str) for v in values.values()):
            raise EnvError("values must be a non-empty object of text")
        write_env(self._env_path, values)
        log_event("keys_saved", keys=sorted(values))  # names only, never the values
        self._reload()
        return _done("Keys saved. They apply from the next run.")

    def _youtube_client(self, body: Body) -> Reply:
        content = _text(body, "content")
        if len(content) > MAX_CLIENT_JSON:
            raise EnvError("That file is too big to be a YouTube client file.")
        save_youtube_client(self.data.settings.paths.root, self._env_path, content)
        log_event("youtube_client_saved")
        self._reload()
        return _done("YouTube client file saved. You can sign in now.")

    # ----------------------------------------------------------------- sign-in
    def _start_signin(self, body: Body) -> Reply:
        platform = _text(body, "platform")
        self.signin.start(platform, build_flow(self.data.settings, platform))
        return _done(f"Signing in to {PLATFORMS[platform]}.")

    def _answer(self, body: Body) -> Reply:
        self.signin.answer(_text(body, "address"))
        return _done("Checking the address.")

    def _cancel(self, body: Body) -> Reply:
        self.signin.cancel()
        return _done("Sign-in cancelled.")

    # ---------------------------------------------------------------- schedule
    def _schedule(self, body: Body) -> Reply:
        turn_on = _flag(body, "on")
        try:
            self._switch(self.data.settings.paths.root, turn_on, self.data.settings.config.produce_at)
        except OSError as exc:
            raise ControlError(f"Windows could not start the schedule setup: {exc}") from exc
        log_event("schedule_switch", on=turn_on)
        steps = "Allow the Windows prompt, then type your Windows password." if turn_on else "Allow the Windows prompt."
        return _done(steps)

    # ------------------------------------------------------------------ TikTok
    def _finished_file(self, video_id: int) -> Path:
        renders = self.data.repo.assets(video_id, "render")
        if not renders or not Path(renders[-1].path).is_file():
            raise ControlError(f"Video #{video_id} has no finished file on this computer.")
        return Path(renders[-1].path)

    def _tiktok_kit(self, body: Body) -> Reply:
        video_id = _number(body, "video_id")
        path = self._finished_file(video_id)
        video, cfg = self.data.repo.get_video(video_id), self.data.settings.config
        if not video.script_json:
            raise ControlError(f"Video #{video_id} has no script to take a caption from.")
        script = Script.model_validate_json(video.script_json)
        tools = json.loads(video.tools_json or "[]")
        paid = any(affiliate_for(str(t.get("domain", "")), cfg.affiliates) for t in tools)
        caption = tiktok.tiktok_caption(
            script.caption,
            final_hashtags(script.hashtags, brands(with_products(tools, script)), cfg.channel_hashtags),
            bool(cfg.link_in_bio_url),
            DISCLOSURE if paid else "",
        )
        self._reveal(path)
        return _done("Opened the video's folder.", caption=caption, upload_url=tiktok.UPLOAD_URL)

    def _tiktok_done(self, body: Body) -> Reply:
        video_id = _number(body, "video_id")
        self._finished_file(video_id)
        post = self.data.repo.get_post(video_id, tiktok.PLATFORM)
        if post is None or post.status != "posted":
            self.data.repo.upsert_post(video_id, tiktok.PLATFORM, status="posted", posted_at=utcnow(), error=None)
            log_event("tiktok_posted_by_hand", video_id=video_id)
        return _done(f"Video #{video_id} is marked as posted on TikTok.")
