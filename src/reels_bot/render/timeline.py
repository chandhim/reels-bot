"""Build the video timeline in Python so layout rules are testable (FR-RND-3, FR-QA-4, FR-FMT-1).

Remotion only plays what the timeline says.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field, replace
from typing import Any

from reels_bot.interfaces import Action, Focus, PointTiming
from reels_bot.voice.tts import SegmentTiming

MIN_HOOK_S = 3.0
TAIL_S = 0.6
MIN_PLAYBACK_RATE = 0.5
MIN_SEEN_S = 0.3  # anything shorter cannot be made out


@dataclass(frozen=True)
class RecordingInfo:
    src: str  # file name inside the work folder (Remotion public dir)
    duration_s: float
    points: list[PointTiming]
    tool_index: int = 0
    focus: list[Focus] = field(default_factory=list)
    events: list[Action] | None = None  # None: filmed before a log was kept


@dataclass(frozen=True)
class Layer:
    src: str
    src_from: float
    playback_rate: float = 1.0
    focus: list[Focus] = field(default_factory=list)  # close-ups, timed from the start of the shot


@dataclass(frozen=True)
class Shot:
    kind: str  # recording | split | outro
    start: float
    end: float
    layers: list[Layer]
    text: str = ""
    point_index: int | None = None
    zoom: bool = False
    active_layer: int | None = None
    backdrop: str | None = None  # stock clip shown blurred behind the shot

    @property
    def duration(self) -> float:
        return self.end - self.start


@dataclass(frozen=True)
class Timeline:
    duration_s: float
    shots: list[Shot] = field(default_factory=list)
    covers: list[dict[str, Any]] = field(default_factory=list)  # the top of each tool's page, for the thumbnail

    def recording_share(self) -> float:
        """Share of runtime that shows a real screen recording (C-4)."""
        if self.duration_s <= 0:
            return 0.0
        on = sum(s.duration for s in self.shots if s.kind in ("recording", "split"))
        return on / self.duration_s

    def actions(self, recordings: list[RecordingInfo]) -> list[Action] | None:
        """What a viewer sees being done on the page, at the times in the finished video; None when that is unknown.

        Split screens show only a strip of each page, so what was done may be outside it. The ending repeats earlier
        footage and is not listed again.
        """
        filmed = {r.src: r.events for r in recordings}
        if any(events is None for events in filmed.values()) or any(s.kind == "split" for s in self.shots):
            return None
        shown = []
        for shot in (s for s in self.shots if s.kind == "recording"):
            for layer in shot.layers:
                for event in filmed.get(layer.src) or []:
                    start = shot.start + (event.start_s - layer.src_from) / layer.playback_rate
                    end = shot.start + (event.end_s - layer.src_from) / layer.playback_rate
                    end = min(end, shot.end)
                    if start >= shot.start - 0.01 and end - start >= MIN_SEEN_S:
                        shown.append(Action(event.kind, round(start, 2), round(end, 2)))
        return shown

    def to_props(self) -> list[dict[str, Any]]:
        return [asdict(s) for s in self.shots]


def _layer(rec: RecordingInfo, point_index: int | None, seconds: float) -> Layer:
    """Play the footage filmed for this point, and only that: slow it down rather than show the next point early."""
    window = next((p for p in rec.points if p.index == point_index), None)
    if window is None:  # the top of the page, filmed before the first point
        start, end = 0.0, min((p.start_s for p in rec.points), default=rec.duration_s)
    else:
        start, end = window.start_s, window.end_s
    available = max(0.0, min(end, rec.duration_s) - start)
    rate = round(max(MIN_PLAYBACK_RATE, min(1.0, available / seconds) if seconds > 0 else 1.0), 3)
    focus = [replace(f, at_s=round((f.at_s - start) / rate, 3)) for f in rec.focus if start <= f.at_s < end]
    return Layer(rec.src, round(start, 3), rate, focus)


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
    opening = _layer(recordings[0], None, hook_end)
    shots.append(Shot("recording", 0.0, hook_end, [opening], text=hook_text, backdrop=broll[0] if broll else None))

    by_tool = {r.tool_index: r for r in recordings}
    point_starts = [hook_end, segments[2].start_s, segments[3].start_s]
    point_ends = [segments[2].start_s, segments[3].start_s, cta_start]
    for i in range(3):
        start, end = point_starts[i], point_ends[i]
        if end - start <= 0.05:
            continue
        if fmt == "tool_vs_tool" and len(recordings) >= 2:
            # Each half shows only a strip of the page, which a close-up could leave.
            layers = [replace(_layer(by_tool.get(t, recordings[0]), i, end - start), focus=[]) for t in (0, 1)]
            active = point_tools[i] if i < 2 else None
            shots.append(Shot("split", start, end, layers, text=on_screen[i], point_index=i, active_layer=active))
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

    # The product stays in view while it is introduced; with several tools their cards need the room.
    ending = [_layer(recordings[0], None, total - cta_start)] if len(recordings) == 1 else []
    shots.append(Shot("outro", cta_start, total, ending, text=cta_text, backdrop=broll[-1] if broll else None))
    covers = [asdict(Layer(r.src, 0.0)) for r in sorted(recordings, key=lambda r: r.tool_index)]
    return Timeline(round(total, 3), shots, covers)
