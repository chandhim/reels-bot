"""Dashboard routes that replace the command line: health check, keys, settings, sign-in, jobs and schedule.

Every change needs the session token (same rule as posting). Reads return no secret in full.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException
from pydantic import BaseModel

from reels_bot.config import ConfigError, Paths, Settings, load_settings
from reels_bot.dashboard import schedule, setup_io
from reels_bot.dashboard.jobs import JobError, JobRunner
from reels_bot.dashboard.signin import Ask, Flow, SignIn, SignInError
from reels_bot.ops.log import log_event

if TYPE_CHECKING:
    from reels_bot.app import App
    from reels_bot.dashboard.server import BotHolder

MAX_CLIENT_JSON = 20_000


@dataclass
class Admin:
    root: Path
    jobs: JobRunner
    signin: SignIn
    rebuild: Callable[[], App]
    run_doctor: Callable[[Path, bool], list[Any]] | None = None
    schedule_status: Callable[[], dict[str, Any]] = schedule.task_status
    switch_schedule: Callable[[Path, bool, str], None] = schedule.switch_schedule

    @property
    def env_path(self) -> Path:
        return self.root / ".env"

    @property
    def config_path(self) -> Path:
        return self.root / "config.yaml"

    def settings(self) -> Settings:
        try:
            return load_settings(self.root)
        except ConfigError as exc:
            raise HTTPException(422, str(exc)) from exc


class EnvChange(BaseModel):
    values: dict[str, str]


class ClientFile(BaseModel):
    content: str


class ConfigChange(BaseModel):
    changes: dict[str, Any]


class JobRequest(BaseModel):
    count: int | None = None


class Pasted(BaseModel):
    address: str


def register(api: FastAPI, admin: Admin, holder: BotHolder, require_token: Callable[..., None]) -> None:
    guard = [Depends(require_token)]

    def reload_bot() -> None:
        try:
            holder.bot = admin.rebuild()
        except Exception as exc:  # the old bot keeps serving; the page shows why
            log_event("dashboard_reload_failed", error=type(exc).__name__)
            raise HTTPException(422, f"Saved, but the bot could not reload: {exc}") from exc

    # ------------------------------------------------------------ health
    @api.get("/api/setup/health")
    def health(online: bool = False) -> dict[str, Any]:
        from reels_bot.doctor import run_doctor

        checks = (admin.run_doctor or run_doctor)(admin.root, online)
        return {"checks": [asdict(c) for c in checks]}

    # ------------------------------------------------------------ keys
    @api.get("/api/setup/env")
    def env() -> dict[str, Any]:
        values = setup_io.read_env(admin.env_path)
        client = values.get("YOUTUBE_CLIENT_SECRET_PATH", "")
        from reels_bot.ops.tokens import TokenStore

        store = TokenStore(Paths(admin.root).tokens)
        return {
            "keys": setup_io.env_summary(admin.env_path),
            "youtube_client": {"set": bool(client) and Path(client).is_file(), "path": client},
            "signed_in": {platform: store.exists(platform) for platform in ("youtube", "instagram", "facebook")},
        }

    @api.post("/api/setup/env", dependencies=guard)
    def save_env(body: EnvChange) -> dict[str, Any]:
        try:
            setup_io.write_env(admin.env_path, body.values)
        except setup_io.SetupError as exc:
            raise HTTPException(422, str(exc)) from exc
        log_event("dashboard_env_saved", keys=sorted(body.values))
        reload_bot()
        return env()

    @api.post("/api/setup/youtube-client", dependencies=guard)
    def youtube_client(body: ClientFile) -> dict[str, Any]:
        if len(body.content) > MAX_CLIENT_JSON:
            raise HTTPException(422, "That file is too big to be an OAuth client JSON")
        try:
            setup_io.save_youtube_client(admin.root, admin.env_path, body.content)
        except setup_io.SetupError as exc:
            raise HTTPException(422, str(exc)) from exc
        log_event("dashboard_youtube_client_saved")
        reload_bot()
        return env()

    # ------------------------------------------------------------ settings
    @api.get("/api/setup/config")
    def config() -> dict[str, Any]:
        return setup_io.config_summary(admin.settings().config)

    @api.post("/api/setup/config", dependencies=guard)
    def save_config(body: ConfigChange) -> dict[str, Any]:
        try:
            setup_io.update_config(admin.config_path, body.changes)
        except setup_io.SetupError as exc:
            raise HTTPException(422, str(exc)) from exc
        log_event("dashboard_config_saved", fields=sorted(body.changes))
        reload_bot()
        return config()

    # ------------------------------------------------------------ sign-in
    @api.get("/api/signin")
    def signin_state() -> dict[str, Any]:
        return admin.signin.state.to_dict()

    @api.post("/api/signin/{platform}", dependencies=guard)
    def signin_start(platform: str) -> dict[str, Any]:
        flow = _signin_flow(admin.settings(), platform)
        try:
            return admin.signin.start(platform, flow).to_dict()
        except SignInError as exc:
            raise HTTPException(409, str(exc)) from exc

    @api.post("/api/signin-answer", dependencies=guard)
    def signin_answer(body: Pasted) -> dict[str, Any]:
        try:
            admin.signin.answer(body.address)
        except SignInError as exc:
            raise HTTPException(409, str(exc)) from exc
        return admin.signin.state.to_dict()

    @api.post("/api/signin-cancel", dependencies=guard)
    def signin_cancel() -> dict[str, Any]:
        admin.signin.cancel()
        return admin.signin.state.to_dict()

    # ------------------------------------------------------------ jobs
    @api.get("/api/jobs")
    def jobs() -> list[dict[str, Any]]:
        return admin.jobs.snapshot()

    @api.post("/api/jobs/{kind}", dependencies=guard)
    def start_job(kind: str, body: JobRequest | None = None) -> list[dict[str, Any]]:
        try:
            admin.jobs.start(kind, body.count if body else None)
        except JobError as exc:
            raise HTTPException(409, str(exc)) from exc
        log_event("dashboard_job_started", kind=kind)
        return admin.jobs.snapshot()

    @api.post("/api/job-stop/{job_id}", dependencies=guard)
    def stop_job(job_id: int) -> list[dict[str, Any]]:
        try:
            admin.jobs.stop(job_id)
        except JobError as exc:
            raise HTTPException(404, str(exc)) from exc
        return admin.jobs.snapshot()

    # ------------------------------------------------------------ schedule
    @api.get("/api/schedule")
    def schedule_state() -> dict[str, Any]:
        return {**admin.schedule_status(), "log": schedule.setup_log(admin.root)}

    @api.post("/api/schedule/{action}", dependencies=guard)
    def schedule_switch(action: str) -> dict[str, Any]:
        if action not in ("on", "off"):
            raise HTTPException(404)
        produce_at = admin.settings().config.produce_at
        try:
            admin.switch_schedule(admin.root, action == "on", produce_at)
        except (OSError, ValueError) as exc:
            raise HTTPException(422, f"Could not start the schedule setup: {exc}") from exc
        log_event("dashboard_schedule_switch", action=action)
        return {"started": True}


def _signin_flow(settings: Settings, platform: str) -> Flow:
    """Build the sign-in for a platform from the current .env, or say what is missing."""
    from reels_bot.http import HttpClient
    from reels_bot.ops.tokens import TokenStore

    s = settings.secrets
    store = TokenStore(settings.paths.tokens)
    if platform == "youtube":
        if not s.youtube_client_secret_path or not Path(s.youtube_client_secret_path).is_file():
            raise HTTPException(422, "Add the YouTube OAuth client file first")

        def youtube(_ask: Ask) -> None:
            from reels_bot.publish.youtube import auth_youtube

            auth_youtube(s.youtube_client_secret_path, store)

        return youtube
    if platform == "instagram":
        app_id = s.instagram_app_id or s.meta_app_id
        secret = s.instagram_app_secret or s.meta_app_secret
        if not app_id or not secret:
            raise HTTPException(422, "Add the Instagram (or Meta) app ID and secret under Keys first")

        def instagram(ask: Ask) -> None:
            from reels_bot.ops.meta_auth import auth_instagram

            auth_instagram(HttpClient(), store, app_id, secret, s.meta_redirect_uri, ask)

        return instagram
    if platform == "facebook":
        page_id = settings.config.platforms.facebook.page_id
        if not s.meta_app_id or not s.meta_app_secret:
            raise HTTPException(422, "Add the Meta app ID and secret under Keys first")
        if not page_id:
            raise HTTPException(422, "Add the Facebook Page ID under Posting settings first")

        def facebook(ask: Ask) -> None:
            from reels_bot.ops.meta_auth import auth_facebook

            auth_facebook(HttpClient(), store, s.meta_app_id, s.meta_app_secret, s.meta_redirect_uri, page_id, ask)

        return facebook
    raise HTTPException(404, "Unknown platform")
