"""Local admin dashboard: see every video, watch it, post or reject it, lift a pause.

Runs on 127.0.0.1 only. Owner actions need the per-session token that is embedded in the page, and requests
must name a local host, so other websites open in the same browser cannot trigger uploads.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, Response
from starlette.middleware.trustedhost import TrustedHostMiddleware

from reels_bot.db.models import Video, VideoState
from reels_bot.ops.log import log_event
from reels_bot.ops.scheduler import LockBusy, file_lock
from reels_bot.publish.common import tiktok_caption
from reels_bot.qa.gate import CRITERIA

if TYPE_CHECKING:
    from reels_bot.app import App
    from reels_bot.dashboard.admin import Admin

TOKEN_HEADER = "X-Dashboard-Token"
LOCAL_HOSTS = ["127.0.0.1", "localhost"]
PUBLISH_LOCK = "publish-due"  # the same lock the scheduled publisher takes, so one upload runs at a time
VIDEO_LIMIT = 200
TIKTOK = "tiktok"
TIKTOK_UPLOAD_URL = "https://www.tiktok.com/tiktokstudio/upload"
STATIC = Path(__file__).parent / "static"
STATIC_TYPES = {
    "app.css": "text/css",
    "common.js": "text/javascript",
    "app.js": "text/javascript",
    "run.js": "text/javascript",
    "setup.js": "text/javascript",
}
VERSION_LENGTH = 12  # hex characters of the content hash put in static file addresses
SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; media-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def reveal_in_folder(path: Path) -> None:
    """Open the file's folder with the file selected, ready to drag into TikTok Studio."""
    if sys.platform == "win32":
        subprocess.Popen(["explorer", f"/select,{path}"])  # path comes from the database, not the request
    elif sys.platform == "darwin":
        subprocess.Popen(["open", "-R", str(path)])
    else:
        subprocess.Popen(["xdg-open", str(path.parent)])


def versioned_static(html: str) -> str:
    """Add each static file's content hash to its address in the page.

    A browser that saved a file from an older dashboard would otherwise keep showing the old look; a new
    address after every change means it always fetches the current file.
    """
    for name in STATIC_TYPES:
        digest = hashlib.sha256((STATIC / name).read_bytes()).hexdigest()[:VERSION_LENGTH]
        html = html.replace(f'"/static/{name}"', f'"/static/{name}?v={digest}"')
    return html


class BotHolder:
    """The App the routes use. Saving settings swaps in a fresh one so new keys take effect at once."""

    def __init__(self, bot: App) -> None:
        self.bot = bot


def create_app(
    bot: App,
    token: str,
    reveal: Callable[[Path], None] = reveal_in_folder,
    admin: Admin | None = None,
) -> FastAPI:
    holder = BotHolder(bot)
    api = FastAPI(title="reels-bot dashboard", docs_url=None, redoc_url=None, openapi_url=None)
    api.add_middleware(TrustedHostMiddleware, allowed_hosts=LOCAL_HOSTS, www_redirect=False)

    @api.middleware("http")
    async def security_headers(request: Request, call_next: Any) -> Response:
        response: Response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response

    def require_token(request: Request) -> None:
        sent = request.headers.get(TOKEN_HEADER, "")
        if not hmac.compare_digest(sent.encode(), token.encode()):
            raise HTTPException(403, "missing or wrong dashboard token; reload the page")

    @api.get("/", response_class=HTMLResponse)
    def page() -> str:
        html = (STATIC / "index.html").read_text(encoding="utf-8").replace("__TOKEN__", token)
        return versioned_static(html)

    @api.get("/static/{name}")
    def static(name: str) -> FileResponse:
        if name not in STATIC_TYPES:  # fixed allow-list: no paths from the request reach the disk
            raise HTTPException(404)
        return FileResponse(STATIC / name, media_type=STATIC_TYPES[name])

    @api.get("/api/overview")
    def overview() -> dict[str, Any]:
        bot = holder.bot
        return overview_of(bot)

    @api.get("/api/videos")
    def videos() -> list[dict[str, Any]]:
        bot = holder.bot
        return [video_row(bot, v) for v in bot.repo.recent_videos(VIDEO_LIMIT)]

    @api.get("/media/{video_id}")
    def media(video_id: int) -> FileResponse:
        bot = holder.bot
        path = render_path(bot, video_id)
        if path is None:
            raise HTTPException(404, "no rendered video")
        return FileResponse(path, media_type="video/mp4")

    @api.post("/api/videos/{video_id}/publish", dependencies=[Depends(require_token)])
    def publish(video_id: int) -> dict[str, Any]:
        bot = holder.bot
        video = _video_or_404(bot, video_id)
        if video.state == VideoState.POSTED.value:
            raise HTTPException(409, "already posted")
        if render_path(bot, video_id) is None:
            raise HTTPException(409, "this video has no rendered file to post")
        try:
            with file_lock(bot.s.settings.paths.locks / f"{PUBLISH_LOCK}.lock"):
                results = bot.publisher.publish_video(bot.repo.get_video(video_id))
        except LockBusy as exc:
            raise HTTPException(409, "another upload is running; try again in a minute") from exc
        log_event("dashboard_publish", video_id=video_id, results=results)
        return {"results": results, "video": video_row(bot, bot.repo.get_video(video_id))}

    @api.post("/api/videos/{video_id}/reject", dependencies=[Depends(require_token)])
    def reject(video_id: int) -> dict[str, Any]:
        bot = holder.bot
        video = _video_or_404(bot, video_id)
        if video.state == VideoState.POSTED.value:
            raise HTTPException(409, "already posted; remove it on the platform instead")
        reason = "rejected by owner in the dashboard"
        bot.repo.transition(video_id, VideoState.REJECTED, reason, reject_reason=reason)
        log_event("dashboard_reject", video_id=video_id)
        return {"video": video_row(bot, bot.repo.get_video(video_id))}

    @api.post("/api/videos/{video_id}/tiktok", dependencies=[Depends(require_token)])
    def tiktok_kit(video_id: int) -> dict[str, Any]:
        """Manual TikTok upload: TikTok's API only posts privately for unreviewed apps (see DECISIONS.md)."""
        bot = holder.bot
        video = _video_or_404(bot, video_id)
        path = render_path(bot, video_id)
        if path is None:
            raise HTTPException(409, "this video has no rendered file to upload")
        hashtags = bot.producer.hashtags_for(video)
        caption = tiktok_caption(bot.producer.script_of(video).caption, hashtags, bool(bot.cfg.link_in_bio_url))
        reveal(path)
        log_event("dashboard_tiktok_kit", video_id=video_id)
        return {"caption": caption, "upload_url": TIKTOK_UPLOAD_URL, "file": str(path)}

    @api.post("/api/videos/{video_id}/tiktok/done", dependencies=[Depends(require_token)])
    def tiktok_done(video_id: int) -> dict[str, Any]:
        bot = holder.bot
        _video_or_404(bot, video_id)
        post = bot.repo.get_post(video_id, TIKTOK)
        if post is None or post.status != "posted":
            bot.repo.upsert_post(video_id, TIKTOK, status="posted", posted_at=bot.s.now(), error=None)
            log_event("dashboard_tiktok_done", video_id=video_id)
        return {"video": video_row(bot, bot.repo.get_video(video_id))}

    @api.post("/api/resume", dependencies=[Depends(require_token)])
    def resume() -> dict[str, Any]:
        bot = holder.bot
        bot.killswitch.resume()
        log_event("dashboard_resume")
        return overview_of(bot)

    if admin is not None:
        from reels_bot.dashboard.admin import register

        register(api, admin, holder, require_token)

    return api


# ---------------------------------------------------------------------- views


def _video_or_404(bot: App, video_id: int) -> Video:
    try:
        return bot.repo.get_video(video_id)
    except KeyError as exc:
        raise HTTPException(404, "no such video") from exc


def render_path(bot: App, video_id: int) -> Path | None:
    """The video's latest render, if it is still on disk. Paths come from the database, never the request."""
    renders = bot.repo.assets(video_id, "render")
    if not renders:
        return None
    path = Path(renders[-1].path)
    return path if path.is_file() else None


def overview_of(bot: App) -> dict[str, Any]:
    state = bot.killswitch.state()
    counts: dict[str, int] = {s.value: 0 for s in VideoState}
    for video in bot.repo.videos_in(list(VideoState)):
        counts[video.state] = counts.get(video.state, 0) + 1
    usage = {u.service: {"service": u.service, "calls": u.calls, "errors": u.errors} for u in bot.repo.usage_for_day()}
    gemini = usage.setdefault("gemini", {"service": "gemini", "calls": 0, "errors": 0})
    gemini["limit"] = bot.cfg.gemini.max_calls_per_day
    queue = sorted(bot.repo.videos_in([VideoState.QUEUED]), key=lambda v: (v.slot_at is None, v.slot_at))
    return {
        "dry_run": bot.cfg.dry_run,
        "paused": state.paused,
        "pause_reason": f"{state.kind}: {state.reason}" if state.paused else "",
        "platforms": bot.cfg.platforms.enabled_names(),
        "gate": {"min_avg": bot.cfg.quality.gate_min_avg, "min_single": bot.cfg.quality.gate_min_single},
        "counts": counts,
        "usage": sorted(usage.values(), key=lambda u: str(u["service"])),
        "queue": [{"id": v.id, "slot_at": _iso(v.slot_at)} for v in queue],
    }


def video_row(bot: App, video: Video) -> dict[str, Any]:
    script = json.loads(video.script_json) if video.script_json else {}
    has_video = render_path(bot, video.id) is not None
    return {
        "id": video.id,
        "title": script.get("title") or f"Video {video.id}",
        "state": video.state,
        "format": video.format,
        "created_at": _iso(video.created_at),
        "slot_at": _iso(video.slot_at),
        "tools": bot.producer.brands_of(video),
        "hashtags": bot.producer.hashtags_for(video) if script else [],
        "hook": script.get("hook", ""),
        "scores": _scores(bot, video.id),
        "posts": _posts(bot, video.id),
        "note": video.reject_reason or video.last_error or "",
        "has_video": has_video,
        "can_publish": has_video and video.state != VideoState.POSTED.value,
        "can_reject": video.state not in (VideoState.POSTED.value, VideoState.REJECTED.value),
        "tiktok_done": any(p["platform"] == TIKTOK and p["status"] == "posted" for p in _posts(bot, video.id)),
    }


def _scores(bot: App, video_id: int) -> dict[str, Any] | None:
    rows = bot.repo.gate_scores(video_id)
    if not rows:
        return None
    last = rows[-1]
    values = {c: float(getattr(last, c)) for c in CRITERIA}
    return {
        **values,
        "average": round(sum(values.values()) / len(values), 2),
        "passed": last.passed,
        "attempt": last.attempt,
        "reasons": json.loads(last.reasons_json or "{}"),
    }


def _posts(bot: App, video_id: int) -> list[dict[str, Any]]:
    out = []
    for post in bot.repo.posts_for_video(video_id):
        stat = bot.repo.get_stat(post.id, "7d") or bot.repo.get_stat(post.id, "48h")
        out.append(
            {
                "platform": post.platform,
                "status": post.status,
                "url": post.url,
                "posted_at": _iso(post.posted_at),
                "views": stat.views if stat else None,
                "likes": stat.likes if stat else None,
                "error": post.error,
            }
        )
    return out


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None
