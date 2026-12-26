"""Dependency container. Production wiring lives here; tests build a container of fakes."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, TypeVar, cast

from reels_bot.config import Settings
from reels_bot.db.models import utcnow
from reels_bot.db.repo import Repo
from reels_bot.interfaces import (
    LLM,
    TTS,
    Alerter,
    IdeaSource,
    Media,
    PageLoader,
    Publisher,
    Recorder,
    Renderer,
    StatsSource,
    StockVideo,
    ToolFinder,
    Transcriber,
)
from reels_bot.ops.progress import Progress


@dataclass
class Services:
    settings: Settings
    repo: Repo
    llm: LLM
    pages: PageLoader
    recorder: Recorder
    tts: TTS
    media: Media
    stock: StockVideo
    transcriber: Transcriber
    renderer: Renderer
    sources: list[IdeaSource]
    alerter: Alerter
    publishers: dict[str, Publisher] = field(default_factory=dict)
    stats_sources: dict[str, StatsSource] = field(default_factory=dict)
    now: Callable[[], datetime] = utcnow
    tools: ToolFinder | None = None  # finds a tool to use on camera
    safety_checks: bool = True  # P3: score gate, duplicate check, fact check
    progress: Progress = field(init=False)

    def __post_init__(self) -> None:
        self.progress = Progress(self.repo)


T = TypeVar("T")


class _Lazy:
    """Builds a client on first use, so commands like `status` work without every key or package."""

    def __init__(self, factory: Callable[[], Any]) -> None:
        self._factory = factory
        self._obj: Any = None

    def __getattr__(self, name: str) -> Any:
        if self._obj is None:
            self._obj = self._factory()
        return getattr(self._obj, name)


def lazy(factory: Callable[[], T]) -> T:
    return cast(T, _Lazy(factory))


def build_services(settings: Settings, repo: Repo) -> Services:
    """Wire the real clients. Imports are lazy so missing optional packages only fail where used."""
    from reels_bot.broll.pexels import PexelsClient
    from reels_bot.broll.pixabay import PixabayClient
    from reels_bot.broll.stock import MultiStock
    from reels_bot.captions.whisper import WhisperTranscriber
    from reels_bot.gemini import GeminiClient
    from reels_bot.http import HttpClient
    from reels_bot.ideas.sources import GitHubSource, HackerNewsSource, ProductHuntSource
    from reels_bot.media import FFmpeg
    from reels_bot.ops.alerts import make_alerter
    from reels_bot.ops.tokens import TokenStore
    from reels_bot.record.recorder import PlaywrightPages, PlaywrightRecorder
    from reels_bot.record.tool_finder import PlaywrightToolFinder
    from reels_bot.render.remotion import RemotionRenderer
    from reels_bot.voice.tts import KokoroTTS

    cfg, secrets, paths = settings.config, settings.secrets, settings.paths
    http = HttpClient(repo)
    media = FFmpeg()
    store = TokenStore(paths.tokens)
    source_map: dict[str, Callable[[], IdeaSource]] = {
        "hackernews": lambda: HackerNewsSource(http),
        "producthunt": lambda: ProductHuntSource(http, secrets.product_hunt_token),
        "github": lambda: GitHubSource(http, secrets.github_token),
    }
    stock_sites: dict[str, Callable[[], StockVideo]] = {}
    if secrets.pixabay_api_key:
        stock_sites["pixabay"] = lambda: PixabayClient(http, secrets.pixabay_api_key)
    if secrets.pexels_api_key:
        stock_sites["pexels"] = lambda: PexelsClient(http, secrets.pexels_api_key)
    publishers: dict[str, Publisher] = {}
    stats: dict[str, StatsSource] = {}
    if cfg.platforms.youtube.enabled:
        from reels_bot.publish.youtube import YouTubeClient

        yt = YouTubeClient(store, repo, cfg.platforms.youtube.category_id)
        publishers["youtube"] = yt
        stats["youtube"] = yt
    if cfg.platforms.instagram.enabled:
        from reels_bot.publish.instagram import InstagramClient
        from reels_bot.publish.meta import SupabaseStorage

        fallback = SupabaseStorage(http, secrets.supabase_url, secrets.supabase_key) if secrets.supabase_url else None
        ig = InstagramClient(http, store, cfg.platforms.instagram.share_to_feed, fallback)
        publishers["instagram"] = ig
        stats["instagram"] = ig
    if cfg.platforms.facebook.enabled:
        from datetime import timedelta

        from reels_bot.publish.facebook import FacebookClient

        fb = FacebookClient(
            http,
            store,
            cfg.platforms.facebook.page_id,
            posts_last_24h=lambda: repo.posts_in_window("facebook", utcnow() - timedelta(hours=24)),
        )
        publishers["facebook"] = fb
        stats["facebook"] = fb
    return Services(
        settings=settings,
        repo=repo,
        llm=lazy(lambda: GeminiClient(secrets.gemini_api_key, repo, cfg.gemini.max_calls_per_day)),
        pages=PlaywrightPages(repo),
        tools=PlaywrightToolFinder(repo),
        recorder=PlaywrightRecorder(media, repo),
        tts=lazy(lambda: KokoroTTS(cfg.voice.lang_code)),
        media=media,
        stock=lazy(lambda: MultiStock(stock_sites)),
        transcriber=WhisperTranscriber(),
        renderer=RemotionRenderer(paths.remotion),
        sources=[source_map[name]() for name in cfg.ideas.sources],
        alerter=make_alerter(cfg.alerts.channel, secrets, http),
        publishers=publishers,
        stats_sources=stats,
    )
