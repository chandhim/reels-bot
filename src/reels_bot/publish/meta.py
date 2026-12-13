"""Shared Meta (Instagram / Facebook) helpers: Graph version, errors, Supabase fallback hosting."""

from __future__ import annotations

from typing import Any

from reels_bot.http import HttpClient, HttpError
from reels_bot.interfaces import PublishError

GRAPH_VERSION = "v27.0"  # latest Graph API version as of Nov 2026
IG_GRAPH = f"https://graph.instagram.com/{GRAPH_VERSION}"
FB_GRAPH = f"https://graph.facebook.com/{GRAPH_VERSION}"

_RATE_CODES = {4, 17, 32, 613, 80001, 80002}
_TOKEN_CODES = {102, 190, 463, 467}
_PERMISSION_CODES = {10, 200, 3, 299}
_POLICY_CODES = {368}


def classify_meta_error(status: int, body: Any) -> str:
    """Map a Graph API error to temporary | quota | policy | account | permanent."""
    err = body.get("error", {}) if isinstance(body, dict) else {}
    code = int(err.get("code", 0) or 0)
    message = str(err.get("message", "")) + " " + str(err.get("error_user_msg", ""))
    lowered = message.lower()
    if (
        code in _POLICY_CODES
        or "policy" in lowered
        or "violat" in lowered
        or "community standards" in lowered
    ):
        return "policy"
    if "restricted" in lowered or "disabled" in lowered or "suspended" in lowered:
        return "account"
    if code in _RATE_CODES or status == 429:
        return "quota"
    if code in _TOKEN_CODES or code in _PERMISSION_CODES or status == 401:
        return "account"
    if err.get("is_transient") or status >= 500:
        return "temporary"
    return "permanent"


def meta_call(http: HttpClient, service: str, name: str, method: str, url: str, **kwargs: Any) -> Any:
    try:
        response = http.request(service, name, method, url, **kwargs)
    except HttpError as exc:
        kind = classify_meta_error(exc.status_code, exc.body)
        raise PublishError(
            f"{service} {name} failed: HTTP {exc.status_code}", kind=kind, status_code=exc.status_code
        ) from exc
    try:
        return response.json()
    except ValueError:
        return {}


class SupabaseStorage:
    """Temporary public hosting in a free-tier Supabase bucket (FR-PUB-IG-6)."""

    def __init__(self, http: HttpClient, url: str, key: str, bucket: str = "reels") -> None:
        if not url or not key:
            raise PublishError(
                "Supabase fallback is not configured (SUPABASE_URL / SUPABASE_KEY)", kind="permanent"
            )
        self.http = http
        self.base = url.rstrip("/")
        self.key = key
        self.bucket = bucket

    def _headers(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.key}", "apikey": self.key, **(extra or {})}

    def upload(self, name: str, data: bytes) -> str:
        self.http.request(
            "supabase",
            "storage.upload",
            "POST",
            f"{self.base}/storage/v1/object/{self.bucket}/{name}",
            content=data,
            headers=self._headers({"Content-Type": "video/mp4", "x-upsert": "true"}),
            upload=True,
        )
        return f"{self.base}/storage/v1/object/public/{self.bucket}/{name}"

    def delete(self, name: str) -> None:
        self.http.request(
            "supabase",
            "storage.delete",
            "DELETE",
            f"{self.base}/storage/v1/object/{self.bucket}",
            json={"prefixes": [name]},
            headers=self._headers(),
        )
