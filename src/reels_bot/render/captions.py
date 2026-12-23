"""Group caption words into short phrases (FR-RND-4). Done in Python so the rules are testable.

A group is at most 3 words and 16 characters, ends at any punctuation, and breaks at a pause in speech, so it
never runs across two sentences. Groups that overlap big on-screen text (hook, CTA) are dropped: the same words
would otherwise show twice.
"""

from __future__ import annotations

from typing import Any

MAX_GROUP_WORDS = 3
MAX_GROUP_CHARS = 16
PAUSE_BREAK_S = 0.45  # a gap this long in speech starts a new group
MAX_LINGER_S = 0.4  # how long a group stays up after its last word when nothing follows soon
BREAK_AFTER = ".!?,;:"


def _split(words: list[dict[str, Any]]) -> list[list[dict[str, Any]]]:
    groups: list[list[dict[str, Any]]] = []
    current: list[dict[str, Any]] = []
    for word in words:
        text = str(word["text"]).strip()
        if not text:
            continue
        item = {"text": text, "start": float(word["start"]), "end": float(word["end"])}
        if current:
            too_many = len(current) >= MAX_GROUP_WORDS
            too_long = len(" ".join(w["text"] for w in [*current, item])) > MAX_GROUP_CHARS
            paused = item["start"] - current[-1]["end"] > PAUSE_BREAK_S
            if too_many or too_long or paused:
                groups.append(current)
                current = []
        current.append(item)
        if text[-1] in BREAK_AFTER:
            groups.append(current)
            current = []
    if current:
        groups.append(current)
    return groups


def _overlaps(group: list[dict[str, Any]], quiet: list[tuple[float, float]]) -> bool:
    start, end = group[0]["start"], group[-1]["end"]
    return any(start < q_end and end > q_start for q_start, q_end in quiet)


def caption_groups(words: list[dict[str, Any]], quiet: list[tuple[float, float]]) -> list[dict[str, Any]]:
    """[{words: [{text, start, end}], start, end}] in order; each group stays up until the next one starts."""
    kept = [g for g in _split(words) if not _overlaps(g, quiet)]
    out: list[dict[str, Any]] = []
    for i, group in enumerate(kept):
        linger_end = group[-1]["end"] + MAX_LINGER_S
        next_start = kept[i + 1][0]["start"] if i + 1 < len(kept) else None
        end = min(next_start, linger_end) if next_start is not None else linger_end
        out.append({"words": group, "start": group[0]["start"], "end": round(end, 3)})
    return out
