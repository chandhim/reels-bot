"""Interfaces for every external dependency (NFR-10). Tests use fakes; production uses real clients."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

# ---------------------------------------------------------------- data types


@dataclass(frozen=True)
class Candidate:
    name: str
    url: str
    description: str
    source: str
    source_score: float


@dataclass(frozen=True)
class PageSnapshot:
    url: str
    final_url: str
    status: int
    text: str
    html: str
    title: str = ""


@dataclass(frozen=True)
class Stop:
    """One section of a page to film while the voice talks about it."""

    target: str  # phrase copied from the page
    narration: str  # used to find a fitting section when the phrase is gone
    hold_s: float


@dataclass(frozen=True)
class PointTiming:
    index: int
    start_s: float
    end_s: float
    found: bool


@dataclass(frozen=True)
class RecordingResult:
    path: Path
    duration_s: float
    points: list[PointTiming]


@dataclass(frozen=True)
class ProbeInfo:
    width: int
    height: int
    fps: float
    duration_s: float
    has_audio: bool
    size_bytes: int
    video_codec: str = ""
    audio_codec: str = ""


@dataclass(frozen=True)
class StockClip:
    clip_id: int
    url: str
    creator: str
    width: int
    height: int
    duration_s: float
    download_url: str
    source: str = "pexels"

    @property
    def key(self) -> str:
        """Unique across stock sites, so ids from Pexels and Pixabay never clash."""
        return f"{self.source}:{self.clip_id}"


@dataclass(frozen=True)
class Word:
    text: str
    start_s: float
    end_s: float


@dataclass(frozen=True)
class PublishRequest:
    video_id: int
    path: Path
    title: str
    description: str
    tags: list[str]
    ai_label: bool
    link: str


@dataclass(frozen=True)
class PublishResult:
    remote_id: str
    url: str
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class RemoteStatus:
    state: str  # processing | ok | rejected | failed
    reason: str = ""


@dataclass(frozen=True)
class PostMetrics:
    views: int = 0
    likes: int = 0
    comments: int = 0
    shares: int = 0
    saves: int = 0
    avg_view_pct: float | None = None


class PublishError(RuntimeError):
    """A publish failure. `kind` drives retry and kill-switch decisions."""

    def __init__(self, message: str, kind: str = "temporary", status_code: int | None = None) -> None:
        super().__init__(message)
        self.kind = kind  # temporary | policy | account | quota | permanent
        self.status_code = status_code


class PageBlocked(RuntimeError):
    """The page needs a login, shows a CAPTCHA/bot check, or is mostly blank (FR-REC-4)."""


# ---------------------------------------------------------------- protocols


class LLM(Protocol):
    def generate_json(
        self, model: str, prompt: str, schema: dict[str, Any], images: list[bytes] | None = None
    ) -> Any: ...

    def embed(self, model: str, text: str) -> list[float]: ...

    def list_models(self) -> list[str]: ...


class IdeaSource(Protocol):
    name: str

    def fetch(self) -> list[Candidate]: ...


class PageLoader(Protocol):
    def load(self, url: str) -> PageSnapshot: ...


class Recorder(Protocol):
    def record(self, url: str, stops: list[Stop], out_dir: Path, intro_s: float) -> RecordingResult: ...


class TTS(Protocol):
    def synthesize(self, text: str, voice: str, out_path: Path) -> float: ...


class Media(Protocol):
    def probe(self, path: Path) -> ProbeInfo: ...

    def to_vertical(self, src: Path, dst: Path, start_s: float = 0.0) -> None: ...

    def trim(self, src: Path, dst: Path, max_s: float) -> None: ...

    def concat_audio(self, parts: list[Path], dst: Path) -> None: ...

    def loudnorm(self, src: Path, dst: Path, target_lufs: float = -16.0) -> None: ...

    def silences(self, path: Path, min_silence_s: float, noise_db: float = -40.0) -> list[tuple[float, float]]: ...

    def sample_frames(self, path: Path, count: int) -> list[bytes]: ...

    def duration(self, path: Path) -> float: ...


class StockVideo(Protocol):
    def search(self, query: str) -> list[StockClip]: ...

    def download(self, clip: StockClip, dst: Path) -> None: ...


class Transcriber(Protocol):
    def transcribe(self, audio: Path) -> list[Word]: ...


class Renderer(Protocol):
    def render(
        self,
        composition: str,
        props_path: Path,
        out_path: Path,
        on_progress: Callable[[float, str], None] | None = None,
    ) -> None: ...


class Publisher(Protocol):
    platform: str

    def publish(self, request: PublishRequest) -> PublishResult: ...

    def status(self, remote_id: str) -> RemoteStatus: ...

    def find_existing(self, request: PublishRequest) -> PublishResult | None:
        """Look for a post of this video made by an interrupted earlier run (AT-2)."""
        ...


class StatsSource(Protocol):
    platform: str

    def metrics(self, remote_id: str) -> PostMetrics: ...


class Alerter(Protocol):
    def send(self, text: str) -> None: ...
