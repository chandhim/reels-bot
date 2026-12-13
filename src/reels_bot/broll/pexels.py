"""Pexels stock video (FR-BRL-1..3)."""

from __future__ import annotations

from pathlib import Path

from reels_bot.http import HttpClient
from reels_bot.interfaces import StockClip, StockVideo

SEARCH_URL = "https://api.pexels.com/videos/search"
MIN_HEIGHT = 1280
MIN_DURATION_S = 4
HOURLY_LIMIT = 200  # Pexels free limit; we stay far below with a daily cap
DAILY_CAP = 150


class PexelsClient:
    def __init__(self, http: HttpClient, api_key: str) -> None:
        if not api_key:
            raise RuntimeError("PEXELS_API_KEY is not set")
        self.http = http
        self.api_key = api_key

    def search(self, query: str) -> list[StockClip]:
        params: dict[str, str | int] = {
            "query": query,
            "orientation": "portrait",
            "size": "medium",
            "per_page": 30,
        }
        data = self.http.get_json(
            "pexels",
            "videos.search",
            SEARCH_URL,
            params=params,
            headers={"Authorization": self.api_key},
            daily_limit=DAILY_CAP,
        )
        clips: list[StockClip] = []
        for video in data.get("videos", []):
            files = [
                f
                for f in video.get("video_files", [])
                if f.get("file_type") == "video/mp4"
                and (f.get("height") or 0) >= MIN_HEIGHT
                and (f.get("height") or 0) > (f.get("width") or 0)
            ]
            if not files:
                continue
            best = min(files, key=lambda f: abs((f.get("height") or 0) - 1920))
            clips.append(
                StockClip(
                    clip_id=int(video["id"]),
                    url=str(video.get("url", "")),
                    creator=str(video.get("user", {}).get("name", "")),
                    width=int(best.get("width") or 0),
                    height=int(best.get("height") or 0),
                    duration_s=float(video.get("duration") or 0),
                    download_url=str(best.get("link", "")),
                    source="pexels",
                )
            )
        return clips

    def download(self, clip: StockClip, dst: Path) -> None:
        response = self.http.request("pexels", "videos.download", "GET", clip.download_url, upload=True)
        dst.write_bytes(response.content)


def pick_clips(stock: StockVideo, queries: list[str], used_keys: set[str], want: int = 2) -> list[StockClip]:
    """Best portrait clips >= 4 s, never one used in the last 30 videos (FR-BRL-1, FR-BRL-2)."""
    chosen: list[StockClip] = []
    taken = set(used_keys)
    for round_index in range(want):
        for query in queries[round_index:] + queries[:round_index]:
            candidates = [
                c
                for c in stock.search(query)
                if c.key not in taken and c.duration_s >= MIN_DURATION_S and c.height >= MIN_HEIGHT
            ]
            if candidates:
                best = max(candidates, key=lambda c: (c.height, -abs(c.duration_s - 8)))
                chosen.append(best)
                taken.add(best.key)
                break
    return chosen
