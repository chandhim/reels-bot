"""YouTube Shorts publishing via the YouTube Data API v3 (FR-PUB-YT-1..5, FR-STAT-1)."""

from __future__ import annotations

import json
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from reels_bot.interfaces import PostMetrics, PublishError, PublishRequest, PublishResult, RemoteStatus
from reels_bot.ops.log import external_call
from reels_bot.ops.tokens import TokenStore
from reels_bot.publish.common import mentions_video

if TYPE_CHECKING:
    from reels_bot.db.repo import Repo

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube.readonly",
    "https://www.googleapis.com/auth/yt-analytics.readonly",
]
TOKEN_NAME = "youtube"
CHUNK_SIZE = 8 * 1024 * 1024

_QUOTA_REASONS = {"quotaExceeded", "uploadLimitExceeded", "rateLimitExceeded", "userRateLimitExceeded"}
_ACCOUNT_REASONS = {
    "forbidden",
    "accountClosed",
    "accountSuspended",
    "youtubeSignupRequired",
    "insufficientPermissions",
}
_POLICY_REASONS = {"invalidVideoMetadata", "videoRejected", "copyright", "termsOfUse", "inappropriate"}


def auth_youtube(client_secret_path: str, store: TokenStore) -> None:
    """FR-PUB-YT-1: one-time installed-app OAuth flow; saves the refresh token."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    flow = InstalledAppFlow.from_client_secrets_file(client_secret_path, SCOPES)
    creds = flow.run_local_server(port=0, access_type="offline", prompt="consent")
    store.save(TOKEN_NAME, json.loads(creds.to_json()))


def classify_google_error(status: int, content: bytes | str) -> str:
    text = content.decode("utf-8", "replace") if isinstance(content, bytes) else content
    try:
        errors = json.loads(text).get("error", {}).get("errors", [])
        reasons = {str(e.get("reason", "")) for e in errors}
    except (ValueError, AttributeError):
        reasons = set()
    if reasons & _QUOTA_REASONS:
        return "quota"
    if reasons & _POLICY_REASONS:
        return "policy"
    if status == 429 or status >= 500:
        return "temporary"
    if status == 401 or reasons & _ACCOUNT_REASONS:
        return "account"
    return "permanent"


def _analytics_start(published_at: str) -> str:
    """The day before publishing: Analytics counts days in Pacific time, which is behind the UTC publish date."""
    if not published_at:
        return "2020-01-01"
    return (date.fromisoformat(published_at[:10]) - timedelta(days=1)).isoformat()


class YouTubeClient:
    platform = "youtube"

    def __init__(self, store: TokenStore, repo: Repo | None, category_id: int = 28) -> None:
        self.store = store
        self.repo = repo
        self.category_id = category_id
        self._service: Any = None
        self._analytics: Any = None
        self._creds: Any = None

    def _credentials(self) -> Any:
        from google.auth.exceptions import TransportError
        from google.auth.transport.requests import Request
        from google.oauth2.credentials import Credentials

        if self._creds is None:
            data = self.store.load(TOKEN_NAME)
            if not data:
                raise PublishError("YouTube is not signed in; run `reels-bot auth youtube`", kind="account")
            self._creds = Credentials.from_authorized_user_info(data, SCOPES)  # type: ignore[no-untyped-call]
        if not self._creds.valid:
            try:
                self._creds.refresh(Request())
            except Exception as exc:
                offline = isinstance(exc, TransportError) or getattr(exc, "retryable", False)
                raise PublishError(
                    f"YouTube token refresh failed: {type(exc).__name__}", kind="temporary" if offline else "account"
                ) from exc
            self.store.save(TOKEN_NAME, json.loads(self._creds.to_json()))
        return self._creds

    def _yt(self) -> Any:
        from googleapiclient.discovery import build

        if self._service is None:
            self._service = build("youtube", "v3", credentials=self._credentials(), cache_discovery=False)
        return self._service

    def _wrap(self, name: str, fn: Any) -> Any:
        from googleapiclient.errors import HttpError

        with external_call(self.repo, "youtube", name) as rec:
            try:
                result = fn()
            except HttpError as exc:
                rec.status = exc.resp.status
                kind = classify_google_error(int(exc.resp.status), exc.content)
                raise PublishError(
                    f"YouTube {name} failed: HTTP {exc.resp.status}", kind=kind, status_code=exc.resp.status
                ) from exc
            rec.status = 200
            return result

    def publish(self, request: PublishRequest) -> PublishResult:
        """FR-PUB-YT-2: resumable videos.insert with the required metadata."""
        from googleapiclient.http import MediaFileUpload

        body = {
            "snippet": {
                "title": request.title,
                "description": request.description[:4900],
                "tags": [t.lstrip("#") for t in request.tags][:15],
                "categoryId": str(self.category_id),
                "defaultLanguage": "en",
            },
            "status": {
                "privacyStatus": "public",
                "selfDeclaredMadeForKids": False,
                "containsSyntheticMedia": request.ai_label,
                "embeddable": True,
            },
        }
        media = MediaFileUpload(str(request.path), mimetype="video/mp4", chunksize=CHUNK_SIZE, resumable=True)
        insert = self._yt().videos().insert(part="snippet,status", body=body, media_body=media)

        def upload() -> Any:
            response = None
            while response is None:
                _status, response = insert.next_chunk()
            return response

        response = self._wrap("videos.insert", upload)
        video_id = str(response["id"])
        return PublishResult(video_id, f"https://youtube.com/shorts/{video_id}")

    def set_thumbnail(self, remote_id: str, path: Path) -> None:
        """Custom cover. For Shorts, YouTube only applies it once the video has been processed."""
        from googleapiclient.http import MediaFileUpload

        media = MediaFileUpload(str(path), mimetype="image/jpeg")
        self._wrap("thumbnails.set", lambda: self._yt().thumbnails().set(videoId=remote_id, media_body=media).execute())

    def find_existing(self, request: PublishRequest) -> PublishResult | None:
        """AT-2: find an upload of this video (its links carry utm_content=<video_id>) among recent uploads."""
        channels = self._wrap(
            "channels.list", lambda: self._yt().channels().list(part="contentDetails", mine=True).execute()
        )
        items = channels.get("items", [])
        if not items:
            return None
        uploads = items[0]["contentDetails"]["relatedPlaylists"]["uploads"]
        listing = self._wrap(
            "playlistItems.list",
            lambda: self._yt().playlistItems().list(part="snippet", playlistId=uploads, maxResults=15).execute(),
        )
        for item in listing.get("items", []):
            snippet = item.get("snippet", {})
            if mentions_video(snippet.get("description"), request.video_id):
                vid = str(snippet["resourceId"]["videoId"])
                return PublishResult(vid, f"https://youtube.com/shorts/{vid}")
        return None

    def status(self, remote_id: str) -> RemoteStatus:
        """FR-PUB-YT-5: read uploadStatus."""
        response = self._wrap(
            "videos.list.status", lambda: self._yt().videos().list(part="status", id=remote_id).execute()
        )
        items = response.get("items", [])
        if not items:
            return RemoteStatus("failed", "video not found after upload")
        status = items[0].get("status", {})
        upload = status.get("uploadStatus", "")
        if upload == "rejected":
            return RemoteStatus("rejected", str(status.get("rejectionReason", "")))
        if upload in {"failed", "deleted"}:
            return RemoteStatus("failed", str(status.get("failureReason", upload)))
        if upload == "processed":
            return RemoteStatus("ok")
        return RemoteStatus("processing")

    def metrics(self, remote_id: str) -> PostMetrics:
        """FR-STAT-1: views/likes/comments + average view percentage."""
        from googleapiclient.discovery import build

        response = self._wrap(
            "videos.list.statistics",
            lambda: self._yt().videos().list(part="statistics,snippet", id=remote_id).execute(),
        )
        items = response.get("items", [])
        if not items:
            return PostMetrics()
        stats = items[0].get("statistics", {})
        start = _analytics_start(str(items[0].get("snippet", {}).get("publishedAt", "")))
        avg_pct: float | None = None
        try:
            if self._analytics is None:
                self._analytics = build(
                    "youtubeAnalytics", "v2", credentials=self._credentials(), cache_discovery=False
                )
            report = self._wrap(
                "analytics.reports.query",
                lambda: (
                    self._analytics.reports()
                    .query(
                        ids="channel==MINE",
                        startDate=start,
                        endDate=datetime.now(UTC).strftime("%Y-%m-%d"),
                        metrics="averageViewPercentage",
                        filters=f"video=={remote_id}",
                    )
                    .execute()
                ),
            )
            rows = report.get("rows") or []
            avg_pct = float(rows[0][0]) if rows else None
        except PublishError:
            avg_pct = None
        return PostMetrics(
            views=int(stats.get("viewCount", 0)),
            likes=int(stats.get("likeCount", 0)),
            comments=int(stats.get("commentCount", 0)),
            avg_view_pct=avg_pct,
        )
