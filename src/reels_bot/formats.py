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
    "tool_vs_tool": VideoFormat(
        "tool_vs_tool", "ToolVsTool", 2, "Two similar tools side by side on a split screen."
    ),
}

DEFAULT_FORMAT = "tool_spotlight"


def choose_format(suggested: str | None, last: str | None, enabled: list[str], available_tools: int) -> str:
    """Pick the suggested format if allowed; never repeat the last one (FR-FMT-2)."""
    allowed = [f for f in enabled if f in FORMATS and FORMATS[f].tools <= available_tools]
    if not allowed:
        return DEFAULT_FORMAT
    non_repeat = [f for f in allowed if f != last] or allowed
    if suggested in non_repeat:
        return suggested
    # Prefer single-tool formats as the fallback: they are the simplest to make well.
    non_repeat.sort(key=lambda f: (FORMATS[f].tools, enabled.index(f)))
    return non_repeat[0]
