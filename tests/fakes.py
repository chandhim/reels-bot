"""Fakes for every external client (NFR-10). The suite runs fully offline."""

from __future__ import annotations

import hashlib
import json
import math
import re
import wave
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from reels_bot.interfaces import (
    Action,
    Candidate,
    PageSnapshot,
    PointTiming,
    PostMetrics,
    ProbeInfo,
    PublishError,
    PublishRequest,
    PublishResult,
    RecordingResult,
    RemoteStatus,
    StockClip,
    Stop,
    Word,
)
from reels_bot.publish.common import mentions_video

FIXTURES = Path(__file__).parent / "fixtures"

TOOL_HEADINGS = ["Write emails faster", "Summarize long documents", "Works with your calendar"]


def page_html(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def html_to_text(html: str) -> str:
    body = re.sub(r"(?is)<(script|style).*?</\1>", " ", html)
    body = re.sub(r"(?s)<[^>]+>", "\n", body)
    return "\n".join(line.strip() for line in body.splitlines() if line.strip())


# ------------------------------------------------------------------ LLM


def make_script(
    fmt: str, tools: int, *, title: str = "This AI tool writes your emails", hook: str | None = None, filler: str = ""
) -> dict[str, Any]:
    tool_index = {1: [0, 0, 0], 2: [0, 1, 0], 3: [0, 1, 2]}[tools]
    narr = [
        (
            "It drafts a clear reply from a few short notes, "
            "so your busy inbox stops eating your whole morning and you can move on."
        ),
        (
            "Paste a long report into it and it gives you the key points in plain language, "
            "which saves you real reading time every day."
        ),
        (
            "It also connects to your calendar, so it can suggest good meeting times "
            "and fill in the details without any extra typing."
        ),
    ]
    return {
        "title": title,
        "hook": hook or "This free AI tool answers your emails for you",
        "points": [
            {
                "on_screen_text": TOOL_HEADINGS[i],
                "narration": narr[i] + filler,
                "scroll_target": TOOL_HEADINGS[i],
                "tool_index": tool_index[i],
            }
            for i in range(3)
        ],
        "cta": "Follow for a new AI tool every single day.",
        "caption": "An AI assistant that drafts emails, summarizes documents and works with your calendar.",
        "hashtags": ["#ai", "#aitools", "#productivity"],
        "broll_queries": ["person typing laptop", "office desk morning"],
        "format": fmt,
        "products": [{"name": "MailMate", "summary": "an AI assistant that drafts your email replies"}] * tools,
        "thumbnail_text": "Answer emails in seconds",
    }


def bag_vector(text: str, dims: int = 64) -> list[float]:
    vec = [0.0] * dims
    for word in re.findall(r"[a-z]+", text.lower()):
        vec[int(hashlib.md5(word.encode()).hexdigest(), 16) % dims] += 1.0
    norm = math.sqrt(sum(v * v for v in vec)) or 1.0
    return [v / norm for v in vec]


@dataclass
class FakeLLM:
    script_queue: list[Any] = field(default_factory=list)
    judge_queue: list[dict[str, Any]] = field(default_factory=list)
    fact_supported: bool = True
    unsupported_text: str = ""
    idea_overrides: dict[str, dict[str, Any]] = field(default_factory=dict)
    prompts: list[str] = field(default_factory=list)
    calls: dict[str, int] = field(default_factory=dict)
    script_counter: int = 0
    judged_frames: list[int] = field(default_factory=list)

    def _count(self, kind: str) -> None:
        self.calls[kind] = self.calls.get(kind, 0) + 1

    def generate_json(self, model: str, prompt: str, schema: dict[str, Any], images: list[bytes] | None = None) -> Any:
        self.prompts.append(prompt)
        if prompt.startswith("You review AI tools"):
            self._count("score")
            name = re.search(r"Tool name: (.*)", prompt)
            override = self.idea_overrides.get(name.group(1).strip() if name else "", {})
            fmt = re.search(r"one of: (.*)\.", prompt)
            options = [o.strip() for o in fmt.group(1).split(",")] if fmt else ["tool_spotlight"]
            number = re.search(r"(\d+)", name.group(1) if name else "")
            suggested = options[int(number.group(1)) % len(options)] if number else options[0]
            return {
                "category": "productivity",
                "blocked": False,
                "novelty": 8,
                "demo": 8,
                "appeal": 7,
                "suggested_format": suggested,
                "reason": "ok",
                **override,
            }
        if prompt.startswith("You write scripts"):
            self._count("script")
            self.script_counter += 1
            if self.script_queue:
                return self.script_queue.pop(0)
            fmt = re.search(r"Video format: (\w+)", prompt)
            fmt_name = fmt.group(1) if fmt else "tool_spotlight"
            tools = len(re.findall(r"=== TOOL \d", prompt)) or 1
            return make_script(
                fmt_name,
                tools,
                title=f"AI tool number {self.script_counter} for email",
                hook=f"Version {self.script_counter} of a free AI email helper",
            )
        if prompt.startswith("You are a strict reviewer"):
            self._count("judge")
            assert images, "judge must receive frames"
            self.judged_frames.append(len(images))
            if self.judge_queue:
                return self.judge_queue.pop(0)
            return {
                "hook": 8,
                "clarity": 8,
                "usefulness": 8,
                "visual": 8,
                "reasons": {"hook": "good", "clarity": "good", "usefulness": "good", "visual": "good"},
            }
        if prompt.startswith("Check each narration sentence"):
            self._count("factcheck")
            sentences = re.findall(r"^(\d+)\. (.*)$", prompt.split("SENTENCES:")[-1], flags=re.M)
            return {
                "results": [
                    {
                        "index": int(i),
                        "sentence": s,
                        "supported": self.fact_supported and s != self.unsupported_text,
                        "reason": "",
                    }
                    for i, s in sentences
                ]
            }
        raise AssertionError(f"unexpected prompt: {prompt[:80]}")

    def embed(self, model: str, text: str) -> list[float]:
        self._count("embed")
        return bag_vector(text)

    def list_models(self) -> list[str]:
        return ["fake-text", "fake-judge", "fake-embed"]


# ------------------------------------------------------------------ pages / recording


class FakePages:
    def __init__(self, special: dict[str, str] | None = None) -> None:
        self.special = special or {}
        self.loaded: list[str] = []

    def load(self, url: str) -> PageSnapshot:
        self.loaded.append(url)
        fixture = next((f for key, f in self.special.items() if key in url), "tool_page.html")
        html = page_html(fixture)
        return PageSnapshot(url, url, 200, html_to_text(html), html, "Fixture")


class FakeRecorder:
    def __init__(self, duration: float = 28.0) -> None:
        self.duration = duration
        self.calls: list[tuple[str, list[str]]] = []
        self.stops: list[Stop] = []
        self.tool_error: Exception | None = None  # raised when asked to film a tool

    def record(self, url: str, stops: list[Stop], out_dir: Path, intro_s: float) -> RecordingResult:
        targets = [s.target for s in stops]
        self.stops = stops
        if self.tool_error and any(s.trial for s in stops):
            raise self.tool_error
        self.calls.append((url, targets))
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / "recording.mp4"
        path.write_bytes(b"fake-mp4")
        points = [PointTiming(i, 2.0 + 4.0 * i, 5.0 + 4.0 * i, True) for i in range(len(targets))]
        return RecordingResult(path, self.duration, points, [Action("tap", 2.5, 4.0)])


# ------------------------------------------------------------------ audio / video


def write_wav(path: Path, seconds: float, rate: int = 24000) -> None:
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x00\x00" * int(seconds * rate))


class FakeTTS:
    WORDS_PER_SECOND = 2.6

    def __init__(self) -> None:
        self.texts: list[str] = []
        self.voices: list[str] = []

    def synthesize(self, text: str, voice: str, out_path: Path) -> float:
        self.texts.append(text)
        self.voices.append(voice)
        seconds = max(1.0, len(text.split()) / self.WORDS_PER_SECOND)
        write_wav(out_path, 0.1)
        return round(seconds, 3)


class FakeTranscriber:
    def __init__(self, tts: FakeTTS) -> None:
        self.tts = tts

    def transcribe(self, audio: Path) -> list[Word]:
        words = " ".join(self.tts.texts[-5:]).split()
        return [Word(w, i * 0.38, i * 0.38 + 0.3) for i, w in enumerate(words)]


@dataclass
class FakeMedia:
    probe_info: ProbeInfo = field(
        default_factory=lambda: ProbeInfo(1080, 1920, 30.0, 36.0, True, 12_000_000, "h264", "aac")
    )
    silence: list[tuple[float, float]] = field(default_factory=list)

    def probe(self, path: Path) -> ProbeInfo:
        return self.probe_info

    def to_vertical(self, src: Path, dst: Path, start_s: float = 0.0) -> None:
        dst.write_bytes(src.read_bytes())

    def trim(self, src: Path, dst: Path, max_s: float) -> None:
        dst.write_bytes(src.read_bytes())

    def concat_audio(self, parts: list[Path], dst: Path) -> None:
        dst.write_bytes(b"".join(p.read_bytes() for p in parts))

    def loudnorm(self, src: Path, dst: Path, target_lufs: float = -16.0) -> None:
        dst.write_bytes(src.read_bytes())

    def silences(self, path: Path, min_silence_s: float, noise_db: float = -40.0) -> list[tuple[float, float]]:
        return self.silence

    def sample_frames(self, path: Path, count: int) -> list[bytes]:
        return [b"jpeg"] * count

    def duration(self, path: Path) -> float:
        return self.probe_info.duration_s


class FakeStock:
    def __init__(self) -> None:
        self.next_id = 1000
        self.downloads: list[int] = []

    def search(self, query: str) -> list[StockClip]:
        clips = []
        for _ in range(5):
            self.next_id += 1
            clip_id = self.next_id
            clips.append(
                StockClip(
                    clip_id,
                    f"https://pexels.com/video/{clip_id}",
                    "Jane Doe",
                    1080,
                    1920,
                    8.0,
                    f"https://cdn.example/{clip_id}.mp4",
                )
            )
        return clips

    def download(self, clip: StockClip, dst: Path) -> None:
        self.downloads.append(clip.clip_id)
        dst.write_bytes(b"broll")


class FakeRenderer:
    def __init__(self) -> None:
        self.renders: list[tuple[str, dict[str, Any]]] = []
        self.stills: list[dict[str, Any]] = []

    def still(self, composition: str, props_path: Path, out_path: Path) -> None:
        self.stills.append(json.loads(props_path.read_text(encoding="utf-8")))
        out_path.write_bytes(b"jpeg")

    def render(
        self,
        composition: str,
        props_path: Path,
        out_path: Path,
        on_progress: Callable[[float, str], None] | None = None,
    ) -> None:
        if on_progress:
            on_progress(0.5, "rendering frame 450 of 900")
        self.renders.append((composition, json.loads(props_path.read_text(encoding="utf-8"))))
        out_path.write_bytes(b"final-mp4")


# ------------------------------------------------------------------ sources / publishing / alerts


class FakeSource:
    def __init__(self, name: str, candidates: list[Candidate], fail: bool = False) -> None:
        self.name = name
        self.candidates = candidates
        self.fail = fail

    def fetch(self) -> list[Candidate]:
        if self.fail:
            raise RuntimeError("source down")
        return list(self.candidates)


def candidates(n: int, prefix: str = "tool") -> list[Candidate]:
    return [
        Candidate(
            f"{prefix.title()} {i}", f"https://{prefix}{i}.example.com/", "An AI assistant", "hackernews", 100 - i
        )
        for i in range(n)
    ]


class FakePublisher:
    def __init__(self, platform: str) -> None:
        self.platform = platform
        self.uploads: list[PublishRequest] = []
        self.errors: list[PublishError] = []
        self.remote_status = RemoteStatus("ok")
        self.metric_views: dict[str, int] = {}
        self.thumbnails: list[tuple[str, Path]] = []
        self.thumbnail_error: Exception | None = None

    def set_thumbnail(self, remote_id: str, path: Path) -> None:
        if self.thumbnail_error:
            raise self.thumbnail_error
        self.thumbnails.append((remote_id, path))

    def publish(self, request: PublishRequest) -> PublishResult:
        if self.errors:
            raise self.errors.pop(0)
        self.uploads.append(request)
        remote = f"{self.platform}-{len(self.uploads)}"
        return PublishResult(remote, f"https://{self.platform}.example/{remote}")

    def status(self, remote_id: str) -> RemoteStatus:
        return self.remote_status

    def find_existing(self, request: PublishRequest) -> PublishResult | None:
        for i, up in enumerate(self.uploads, start=1):
            if mentions_video(up.description, request.video_id):
                remote = f"{self.platform}-{i}"
                return PublishResult(remote, f"https://{self.platform}.example/{remote}")
        return None

    def metrics(self, remote_id: str) -> PostMetrics:
        return PostMetrics(views=self.metric_views.get(remote_id, 100))


class FakeAlerter:
    def __init__(self) -> None:
        self.messages: list[str] = []

    def send(self, text: str) -> None:
        self.messages.append(text)
