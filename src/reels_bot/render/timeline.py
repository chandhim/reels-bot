"""Build the video timeline in Python so layout rules are testable (FR-RND-3, FR-QA-4, FR-FMT-1).

Remotion only plays what the timeline says.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from reels_bot.interfaces import PointTiming
from reels_bot.voice.tts import SegmentTiming

MIN_HOOK_S = 3.0
TAIL_S = 0.6
MIN_PLAYBACK_RATE = 0.5


@dataclass(frozen=True)
class RecordingInfo:
    src: str  # file name inside the work folder (Remotion public dir)
    duration_s: float
    points: list[PointTiming]
    tool_index: int = 0


@dataclass(frozen=True)
class Layer:
    src: str
    src_from: float
    playback_rate: float = 1.0


@dataclass(frozen=True)
class Shot:
    kind: str  # broll | recording | split
    start: float
    end: float
    layers: list[Layer]
    text: str = ""
    point_index: int | None = None
    zoom: bool = False
    active_layer: int | None = None

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass(frozen=True)
class Timeline:
    duration_s: float
    shots: list[Shot] = field(default_factory=list)

    def recording_share(self) -> float:
        """Share of runtime that shows a real screen recording (C-4)."""
        if self.duration_s <= 0:
            return 0.0
        on = sum(s.duration for s in self.shots if s.kind in ("recording", "split"))
        return on / self.duration_s

    def to_props(self) -> list[dict[str, Any]]:
        return [asdict(s) for s in self.shots]


def _layer(rec: RecordingInfo, point_index: int | None, seconds: float) -> Layer:
    """Play the recording from the moment its point was highlighted; slow it down if it is too short."""
    start = 0.0
    if point_index is not None:
        match = next((p for p in rec.points if p.index == point_index), None)
        if match is not None:
            start = max(0.0, match.start_s)
    rate = 1.0
    available = rec.duration_s - start
    if available < seconds:
        start = max(0.0, rec.duration_s - seconds)
        available = rec.duration_s - start
        if available < seconds:
            rate = max(MIN_PLAYBACK_RATE, available / seconds) if seconds > 0 else 1.0
    return Layer(rec.src, round(start, 3), round(rate, 3))


def build_timeline(
    fmt: str,
    segments: list[SegmentTiming],
    on_screen: list[str],
    point_tools: list[int],
    recordings: list[RecordingInfo],
    broll: list[str],
    hook_text: str,
    cta_text: str,
) -> Timeline:
    if len(segments) != 5:
        raise ValueError("expected 5 voice segments: hook, 3 points, cta")
    if not recordings:
        raise ValueError("a video needs at least one screen recording (C-4)")
    total = segments[-1].end_s + TAIL_S
    hook_end = max(MIN_HOOK_S, segments[0].end_s + 0.1)
    cta_start = segments[4].start_s
    shots: list[Shot] = []
    hook_src = broll[0] if broll else None
    if hook_src:
        shots.append(Shot("broll", 0.0, hook_end, [Layer(hook_src, 0.0)], text=hook_text))
    else:
        shots.append(
            Shot("recording", 0.0, hook_end, [_layer(recordings[0], None, hook_end)], text=hook_text)
        )

    by_tool = {r.tool_index: r for r in recordings}
    point_starts = [hook_end, segments[2].start_s, segments[3].start_s]
    point_ends = [segments[2].start_s, segments[3].start_s, cta_start]
    for i in range(3):
        start, end = point_starts[i], point_ends[i]
        if end - start <= 0.05:
            continue
        if fmt == "tool_vs_tool" and len(recordings) >= 2:
            layers = [_layer(by_tool.get(t, recordings[0]), i, end - start) for t in (0, 1)]
            active = point_tools[i] if i < 2 else None
            shots.append(
                Shot("split", start, end, layers, text=on_screen[i], point_index=i, active_layer=active)
            )
        else:
            rec = by_tool.get(point_tools[i], recordings[0])
            shots.append(
                Shot(
                    "recording",
                    start,
                    end,
                    [_layer(rec, i, end - start)],
                    text=on_screen[i],
                    point_index=i,
                    zoom=True,
                )
            )

    cta_src = broll[1] if len(broll) > 1 else None
    if cta_src:
        shots.append(Shot("broll", cta_start, total, [Layer(cta_src, 0.0)], text=cta_text))
    else:
        last = by_tool.get(point_tools[-1], recordings[0])
        shots.append(
            Shot("recording", cta_start, total, [_layer(last, None, total - cta_start)], text=cta_text)
        )
    return Timeline(round(total, 3), shots)
