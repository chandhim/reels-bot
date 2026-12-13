"""Video formats and rotation (FR-FMT-1..3)."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class VideoFormat:
    name: str
    composition: str  # Remotion composition id
    tools: int  # how many tools the video shows
    description: str


FORMATS: dict[str, VideoFormat] = {
    "tool_spotlight": VideoFormat("tool_spotlight", "ToolSpotlight", 1, "One tool, three things it does."),
    "hidden_feature": VideoFormat(
        "hidden_feature", "HiddenFeature", 1, "One lesser-known feature of a tool, step by step."
    ),
    "three_tools": VideoFormat(
        "three_tools", "ThreeTools", 3, "Three tools, one point each, a short recording of each."
    ),
    "tool_vs_tool": VideoFormat("tool_vs_tool", "ToolVsTool", 2, "Two similar tools side by side on a split screen."),
}

DEFAULT_FORMAT = "tool_spotlight"


def choose_format(
    suggested: str | None,
    last: str | None,
    enabled: list[str],
    available_tools: int,
    recent: list[str] | None = None,
) -> str:
    """Use the format the idea suits (FR-FMT-3), never the last one (FR-FMT-2).

    When the suggestion can't be used (or was just used while another format is overdue),
    pick the least recently used format, simplest first, so all formats keep rotating.
    """
    allowed = [f for f in enabled if f in FORMATS and FORMATS[f].tools <= available_tools]
    if not allowed:
        return DEFAULT_FORMAT
    non_repeat = [f for f in allowed if f != last] or allowed
    history = recent or []
    window = history[-(len(allowed) - 1) :] if len(allowed) > 1 else []
    overdue = [f for f in non_repeat if f not in window]
    # Follow the suggestion unless it was used very recently while another format is overdue.
    if suggested in non_repeat and (suggested not in history[-2:] or not overdue):
        return suggested

    def last_used(fmt: str) -> int:
        return max((i for i, f in enumerate(history) if f == fmt), default=-1)

    return min(non_repeat, key=lambda f: (last_used(f), FORMATS[f].tools, enabled.index(f)))
