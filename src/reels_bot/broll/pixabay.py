"""Pixabay stock video (FR-BRL-1..3): a free alternative to Pexels.

API: GET https://pixabay.com/api/videos/?key=...&q=... (docs: pixabay.com/api/docs/).
Free limit is 100 requests per 60 s; we stay far below with a daily cap. Most Pixabay
videos are landscape, so we take the 4K ("large") file when there is one and crop it
to vertical, which keeps the result sharp.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from reels_bot.http import HttpClient
from reels_bot.interfaces import StockClip

SEARCH_URL = "https://pixabay.com/api/videos/"
MIN_HEIGHT = 1280
TARGET_HEIGHT = 1920
DAILY_CAP = 150
MAX_QUERY_CHARS = 100
SIZES = ("large", "medium", "small", "tiny")


def best_file(variants: dict[str, Any]) -> dict[str, Any] | None:
    """The size variant closest to 1920 px tall among those at least 1280 px tall."""
    files: list[dict[str, Any]] = [
        variants[s] for s in SIZES if isinstance(variants.get(s), dict) and variants[s].get("url")
    ]
    tall = [f for f in files if int(f.get("height") or 0) >= MIN_HEIGHT]
    if not tall:
        return None
    return min(tall, key=lambda f: abs(int(f.get("height") or 0) - TARGET_HEIGHT))


class PixabayClient:
    source = "pixabay"

    def __init__(self, http: HttpClient, api_key: str) -> None:
        if not api_key:
            raise RuntimeError("PIXABAY_API_KEY is not set")
        self.http = http
        self.api_key = api_key

    def search(self, query: str) -> list[StockClip]:
        params: dict[str, str | int] = {
            "key": self.api_key,
            "q": query[:MAX_QUERY_CHARS],
            "video_type": "film",
            "safesearch": "true",
            "per_page": 30,
        }
        data = self.http.get_json("pixabay", "videos.search", SEARCH_URL, params=params, daily_limit=DAILY_CAP)
        clips: list[StockClip] = []
        for hit in data.get("hits", []):
            best = best_file(hit.get("videos") or {})
            if best is None:
                continue
            clips.append(
                StockClip(
                    clip_id=int(hit["id"]),
                    url=str(hit.get("pageURL", "")),
                    creator=str(hit.get("user", "")),
                    width=int(best.get("width") or 0),
                    height=int(best.get("height") or 0),
                    duration_s=float(hit.get("duration") or 0),
                    download_url=str(best["url"]),
                    source=self.source,
                )
            )
        return clips

    def download(self, clip: StockClip, dst: Path) -> None:
        response = self.http.request("pixabay", "videos.download", "GET", clip.download_url, upload=True)
        dst.write_bytes(response.content)
