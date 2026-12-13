"""Combine every configured stock-video site behind one StockVideo (FR-BRL-1)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from reels_bot.interfaces import StockClip, StockVideo
from reels_bot.ops.log import log_event


class NoStockSource(RuntimeError):
    pass


class MultiStock:
    """Searches each site in order and merges the results; downloads from the clip's own site.

    A site that errors is skipped for that search, so one outage doesn't stop production.
    """

    def __init__(self, sites: dict[str, Callable[[], StockVideo]]) -> None:
        if not sites:
            raise NoStockSource("No stock video key: set PIXABAY_API_KEY or PEXELS_API_KEY in .env")
        self._factories = dict(sites)
        self._clients: dict[str, StockVideo] = {}

    def _client(self, name: str) -> StockVideo:
        if name not in self._clients:
            self._clients[name] = self._factories[name]()
        return self._clients[name]

    def search(self, query: str) -> list[StockClip]:
        clips: list[StockClip] = []
        errors: list[str] = []
        for name in self._factories:
            try:
                clips.extend(self._client(name).search(query))
            except Exception as exc:  # one site failing must not stop the others
                errors.append(f"{name}: {exc}")
                log_event("stock_search_failed", site=name, error=str(exc))
        if not clips and len(errors) == len(self._factories):
            raise RuntimeError("All stock video sites failed: " + "; ".join(errors))
        return clips

    def download(self, clip: StockClip, dst: Path) -> None:
        self._client(clip.source).download(clip, dst)
