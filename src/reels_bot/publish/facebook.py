"""Facebook Page Reels via the Reels Publishing API (FR-PUB-FB-1..4, FR-STAT-3)."""

from __future__ import annotations

from typing import Any

from reels_bot.http import HttpClient
from reels_bot.interfaces import PostMetrics, PublishError, PublishRequest, PublishResult, RemoteStatus
from reels_bot.ops.tokens import TokenStore
from reels_bot.publish.common import mentions_video
from reels_bot.publish.meta import FB_GRAPH, GRAPH_VERSION, meta_call

TOKEN_NAME = "facebook"
SCOPES = ["pages_show_list", "pages_read_engagement", "pages_manage_posts", "read_insights"]
MAX_REELS_PER_24H = 30  # FR-PUB-FB-3
RUPLOAD = f"https://rupload.facebook.com/video-upload/{GRAPH_VERSION}"


class FacebookClient:
    platform = "facebook"

    def __init__(self, http: HttpClient, store: TokenStore, page_id: str, posts_last_24h: Any = None) -> None:
        self.http = http
        self.store = store
        self.page_id = page_id
        self.posts_last_24h = posts_last_24h  # callable -> int

    def _token(self) -> str:
        data = self.store.load(TOKEN_NAME)
        if not data or not data.get("page_token"):
            raise PublishError("Facebook is not signed in; run `reels-bot auth facebook`", kind="account")
        if self.page_id and data.get("page_id") and str(data["page_id"]) != self.page_id:
            raise PublishError("Saved Facebook token is for a different Page", kind="account")
        return str(data["page_token"])

    def publish(self, request: PublishRequest) -> PublishResult:
        if not self.page_id:
            raise PublishError("platforms.facebook.page_id is empty in config.yaml", kind="permanent")
        if self.posts_last_24h is not None and self.posts_last_24h() >= MAX_REELS_PER_24H - 1:
            raise PublishError("Facebook reels limit for 24 hours reached; skipping", kind="limit")
        token = self._token()
        reels_url = f"{FB_GRAPH}/{self.page_id}/video_reels"
        started = meta_call(
            self.http,
            "facebook",
            "video_reels.start",
            "POST",
            reels_url,
            json={"upload_phase": "start", "access_token": token},
        )
        video_id = str(started.get("video_id", ""))
        if not video_id:
            raise PublishError("Facebook did not return a video_id", kind="temporary")
        data = request.path.read_bytes()
        meta_call(
            self.http,
            "facebook",
            "rupload",
            "POST",
            f"{RUPLOAD}/{video_id}",
            content=data,
            upload=True,
            headers={"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(len(data))},
        )
        finish: dict[str, str] = {
            "access_token": token,
            "video_id": video_id,
            "upload_phase": "finish",
            "video_state": "PUBLISHED",
            "description": request.description,
            "title": request.title,
        }
        if request.ai_label:
            finish["is_ai_generated"] = "true"
        meta_call(self.http, "facebook", "video_reels.finish", "POST", reels_url, data=finish)
        info = meta_call(
            self.http,
            "facebook",
            "video.permalink",
            "GET",
            f"{FB_GRAPH}/{video_id}",
            params={"fields": "permalink_url", "access_token": token},
        )
        link = str(info.get("permalink_url", "")) or f"https://www.facebook.com/reel/{video_id}"
        if link.startswith("/"):
            link = "https://www.facebook.com" + link
        return PublishResult(video_id, link)

    def find_existing(self, request: PublishRequest) -> PublishResult | None:
        if not self.page_id:
            return None
        token = self._token()
        data = meta_call(
            self.http,
            "facebook",
            "video_reels.list",
            "GET",
            f"{FB_GRAPH}/{self.page_id}/video_reels",
            params={"fields": "id,description,permalink_url", "limit": 15, "access_token": token},
        )
        for item in data.get("data", []):
            if mentions_video(item.get("description"), request.video_id):
                link = str(item.get("permalink_url", ""))
                if link.startswith("/"):
                    link = "https://www.facebook.com" + link
                return PublishResult(str(item["id"]), link)
        return None

    def status(self, remote_id: str) -> RemoteStatus:
        token = self._token()
        info = meta_call(
            self.http,
            "facebook",
            "video.status",
            "GET",
            f"{FB_GRAPH}/{remote_id}",
            params={"fields": "status", "access_token": token},
        )
        state = str((info.get("status") or {}).get("video_status", ""))
        if state in {"error", "upload_failed", "expired"}:
            return RemoteStatus("failed", state)
        if state == "ready":
            return RemoteStatus("ok")
        return RemoteStatus("processing", state)

    def metrics(self, remote_id: str) -> PostMetrics:
        """FR-STAT-3: plays and reactions from video insights."""
        token = self._token()
        data = meta_call(
            self.http,
            "facebook",
            "video_insights",
            "GET",
            f"{FB_GRAPH}/{remote_id}/video_insights",
            params={"access_token": token},
        )
        plays = 0
        reactions = 0
        for item in data.get("data", []):
            name = str(item.get("name", ""))
            value = (item.get("values") or [{}])[0].get("value", 0)
            if name in {"fb_reels_total_plays", "blue_reels_play_count"}:
                plays = max(plays, int(value or 0))
            elif name == "post_video_likes_by_reaction_type" and isinstance(value, dict):
                reactions = sum(int(v) for v in value.values())
        return PostMetrics(views=plays, likes=reactions)
