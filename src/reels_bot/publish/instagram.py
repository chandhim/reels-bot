"""Instagram Reels via the Instagram API with Instagram Login (FR-PUB-IG-1..6, FR-STAT-2)."""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, Protocol

from reels_bot.http import HttpClient
from reels_bot.interfaces import PostMetrics, PublishError, PublishRequest, PublishResult, RemoteStatus
from reels_bot.ops.log import log_event
from reels_bot.ops.tokens import TokenStore
from reels_bot.publish.meta import IG_GRAPH, meta_call

TOKEN_NAME = "instagram"
SCOPES = [
    "instagram_business_basic",
    "instagram_business_content_publish",
    "instagram_business_manage_insights",
]
STATUS_TIMEOUT_S = 600  # FR-PUB-IG-3
POLL_INTERVAL_S = 15
CAPTION_LIMIT = 2200


class FallbackHost(Protocol):
    def upload(self, name: str, data: bytes) -> str: ...

    def delete(self, name: str) -> None: ...


class InstagramClient:
    platform = "instagram"

    def __init__(
        self,
        http: HttpClient,
        store: TokenStore,
        share_to_feed: bool = True,
        fallback: FallbackHost | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.http = http
        self.store = store
        self.share_to_feed = share_to_feed
        self.fallback = fallback
        self.sleep = sleep
        self.clock = clock

    def _token(self) -> tuple[str, str]:
        data = self.store.load(TOKEN_NAME)
        if not data or not data.get("access_token") or not data.get("user_id"):
            raise PublishError("Instagram is not signed in; run `reels-bot auth instagram`", kind="account")
        return str(data["access_token"]), str(data["user_id"])

    def _call(self, name: str, method: str, url: str, token: str, **kwargs: Any) -> Any:
        headers = {"Authorization": f"Bearer {token}", **kwargs.pop("headers", {})}
        return meta_call(self.http, "instagram", name, method, url, headers=headers, **kwargs)

    def publishing_quota_left(self) -> int:
        """FR-PUB-IG-4: check content_publishing_limit."""
        token, user_id = self._token()
        data = self._call(
            "content_publishing_limit",
            "GET",
            f"{IG_GRAPH}/{user_id}/content_publishing_limit",
            token,
            params={"fields": "quota_usage,config"},
        )
        rows = data.get("data") or [{}]
        usage = int(rows[0].get("quota_usage", 0) or 0)
        total = int((rows[0].get("config") or {}).get("quota_total", 100) or 100)
        return total - usage

    def _container_params(self, request: PublishRequest) -> dict[str, str]:
        params = {
            "media_type": "REELS",
            "caption": request.description[:CAPTION_LIMIT],
            "share_to_feed": "true" if self.share_to_feed else "false",
        }
        if request.ai_label:
            params["is_ai_generated"] = "true"  # FR-PUB-IG-5
        return params

    def _resumable(self, request: PublishRequest, token: str, user_id: str) -> str:
        """FR-PUB-IG-2: container with upload_type=resumable, then upload the bytes to rupload.facebook.com."""
        params = {**self._container_params(request), "upload_type": "resumable"}
        created = self._call(
            "media.create.resumable", "POST", f"{IG_GRAPH}/{user_id}/media", token, data=params
        )
        container_id, upload_uri = str(created.get("id", "")), str(created.get("uri", ""))
        if not container_id or not upload_uri:
            raise PublishError("Instagram did not return a resumable upload URI", kind="temporary")
        data = request.path.read_bytes()
        result = meta_call(
            self.http,
            "instagram",
            "rupload",
            "POST",
            upload_uri,
            content=data,
            upload=True,
            headers={"Authorization": f"OAuth {token}", "offset": "0", "file_size": str(len(data))},
        )
        if isinstance(result, dict) and result.get("success") is False:
            raise PublishError(f"Instagram upload failed: {result.get('debug_info', '')}", kind="temporary")
        return container_id

    def _hosted(self, request: PublishRequest, token: str, user_id: str) -> tuple[str, str]:
        """FR-PUB-IG-6: public URL in a Supabase bucket, passed as video_url."""
        if self.fallback is None:
            raise PublishError(
                "Instagram resumable upload failed and no fallback host is configured", kind="temporary"
            )
        name = f"reel-{request.video_id}-{int(time.time())}.mp4"
        public_url = self.fallback.upload(name, request.path.read_bytes())
        params = {**self._container_params(request), "video_url": public_url}
        created = self._call(
            "media.create.video_url", "POST", f"{IG_GRAPH}/{user_id}/media", token, data=params
        )
        return str(created["id"]), name

    def _wait_finished(self, container_id: str, token: str) -> None:
        """FR-PUB-IG-3: poll status_code until FINISHED, 10 minute timeout."""
        deadline = self.clock() + STATUS_TIMEOUT_S
        while True:
            data = self._call(
                "container.status",
                "GET",
                f"{IG_GRAPH}/{container_id}",
                token,
                params={"fields": "status_code,status"},
            )
            code = str(data.get("status_code", ""))
            if code in {"FINISHED", "PUBLISHED"}:
                return
            if code in {"ERROR", "EXPIRED"}:
                kind = "policy" if "policy" in str(data.get("status", "")).lower() else "permanent"
                raise PublishError(f"Instagram container {code}: {data.get('status', '')}", kind=kind)
            if self.clock() >= deadline:
                raise PublishError("Instagram container not ready after 10 minutes", kind="temporary")
            self.sleep(POLL_INTERVAL_S)

    def publish(self, request: PublishRequest) -> PublishResult:
        token, user_id = self._token()
        if self.publishing_quota_left() <= 0:
            raise PublishError("Instagram publishing limit reached; skipping", kind="limit")
        hosted_name: str | None = None
        try:
            container_id = self._resumable(request, token, user_id)
        except PublishError as exc:
            if exc.kind in {"policy", "account"}:
                raise
            log_event("instagram_resumable_failed", video_id=request.video_id, kind=exc.kind)
            container_id, hosted_name = self._hosted(request, token, user_id)
        try:
            self._wait_finished(container_id, token)
            published = self._call(
                "media_publish",
                "POST",
                f"{IG_GRAPH}/{user_id}/media_publish",
                token,
                data={"creation_id": container_id},
            )
            media_id = str(published["id"])
            info = self._call(
                "media.permalink", "GET", f"{IG_GRAPH}/{media_id}", token, params={"fields": "permalink"}
            )
            return PublishResult(
                media_id, str(info.get("permalink", "")), {"fallback": hosted_name is not None}
            )
        finally:
            if hosted_name and self.fallback is not None:
                try:
                    self.fallback.delete(hosted_name)
                except Exception as exc:  # deletion failure must not hide the publish result
                    log_event("supabase_delete_failed", name=hosted_name, error=str(exc)[:200])

    def find_existing(self, request: PublishRequest) -> PublishResult | None:
        token, user_id = self._token()
        marker = f"utm_content={request.video_id}"
        data = self._call(
            "media.list",
            "GET",
            f"{IG_GRAPH}/{user_id}/media",
            token,
            params={"fields": "id,caption,permalink", "limit": 15},
        )
        for item in data.get("data", []):
            if marker in str(item.get("caption", "")):
                return PublishResult(str(item["id"]), str(item.get("permalink", "")))
        return None

    def status(self, remote_id: str) -> RemoteStatus:
        return RemoteStatus("ok")  # media_publish only returns once the media is live

    def metrics(self, remote_id: str) -> PostMetrics:
        """FR-STAT-2: plays (views), reach, likes, saves, shares."""
        token, _ = self._token()
        data = self._call(
            "media.insights",
            "GET",
            f"{IG_GRAPH}/{remote_id}/insights",
            token,
            params={"metric": "views,reach,likes,comments,saved,shares"},
        )
        values: dict[str, int] = {}
        for item in data.get("data", []):
            series = item.get("values") or [{}]
            values[str(item.get("name"))] = int(
                series[0].get("value", 0) or item.get("total_value", {}).get("value", 0) or 0
            )
        return PostMetrics(
            views=values.get("views", values.get("plays", 0)),
            likes=values.get("likes", 0),
            comments=values.get("comments", 0),
            shares=values.get("shares", 0),
            saves=values.get("saved", 0),
        )
