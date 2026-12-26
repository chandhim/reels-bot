"""Basic quality checks (FR-QA-1..4)."""

from __future__ import annotations

import re
from collections import Counter
from difflib import SequenceMatcher

from reels_bot.config import QualityConfig
from reels_bot.interfaces import ProbeInfo
from reels_bot.script.writer import find_banned

MAX_SIZE_BYTES = 100 * 1024 * 1024
MAX_SILENCE_S = 1.5
MIN_TRANSCRIPT_OVERLAP = 0.9
MIN_LETTER_RUN = 4  # shorter runs match by chance
DISCLOSURE = "Links may earn me a commission."

_ONES = [
    "zero",
    "one",
    "two",
    "three",
    "four",
    "five",
    "six",
    "seven",
    "eight",
    "nine",
    "ten",
    "eleven",
    "twelve",
    "thirteen",
    "fourteen",
    "fifteen",
    "sixteen",
    "seventeen",
    "eighteen",
    "nineteen",
]
_TENS = ["zero", "ten", "twenty", "thirty", "forty", "fifty", "sixty", "seventy", "eighty", "ninety"]
MAX_SPELLED = 999_999


def probe_problems(info: ProbeInfo, quality: QualityConfig) -> list[str]:
    """FR-QA-1 and FR-RND-6."""
    problems: list[str] = []
    if (info.width, info.height) != (1080, 1920):
        problems.append(f"resolution is {info.width}x{info.height}, expected 1080x1920")
    if abs(info.fps - 30) > 0.5:
        problems.append(f"frame rate is {info.fps}, expected 30")
    if not quality.min_duration_s <= info.duration_s <= quality.max_duration_s:
        problems.append(
            f"duration {info.duration_s:.1f}s is outside {quality.min_duration_s:.0f}-{quality.max_duration_s:.0f}s"
        )
    if not info.has_audio:
        problems.append("no audio stream")
    if info.size_bytes >= MAX_SIZE_BYTES:
        problems.append(f"file is {info.size_bytes / 1e6:.0f} MB, must be under 100 MB")
    if info.video_codec and info.video_codec != "h264":
        problems.append(f"video codec is {info.video_codec}, expected h264")
    if info.audio_codec and info.audio_codec != "aac":
        problems.append(f"audio codec is {info.audio_codec}, expected aac")
    return problems


def silence_problems(silences: list[tuple[float, float]], max_s: float = MAX_SILENCE_S) -> list[str]:
    """FR-QA-2."""
    return [f"silence of {end - start:.1f}s at {start:.1f}s" for start, end in silences if end - start > max_s]


def _spell(number: int) -> list[str]:
    """104 -> one hundred four, the way the voice reads it."""
    if number < 20:
        return [_ONES[number]]
    if number < 100:
        return [_TENS[number // 10], *(_spell(number % 10) if number % 10 else [])]
    unit, name = (100, "hundred") if number < 1000 else (1000, "thousand")
    return [*_spell(number // unit), name, *(_spell(number % unit) if number % unit else [])]


def _tokens(text: str) -> list[str]:
    """Lower-case words with numbers spelled out, so "104" and "one hundred four" compare equal."""
    cleaned = re.sub(r"(?<=\d),(?=\d{3})", "", text.lower().replace("’", "").replace("'", "").replace("%", " percent"))
    out: list[str] = []
    for word in re.findall(r"[a-z]+|\d+", cleaned):
        out.extend(_spell(int(word)) if word.isdigit() and int(word) <= MAX_SPELLED else [word])
    return out


def transcript_overlap(transcript: str, narration: str) -> float:
    """Share of the narration found in the transcript, 0..1.

    Uses the better of a word match and a letter match. The letter match ignores spaces, because the
    transcriber often splits or joins product names ("nanocodec" / "nano codec") without mishearing them.
    """
    want, have = _tokens(narration), _tokens(transcript)
    if not want:
        return 1.0
    counts = Counter(have)
    by_word = sum(min(count, counts[word]) for word, count in Counter(want).items()) / len(want)
    want_letters, have_letters = "".join(want), "".join(have)
    blocks = SequenceMatcher(None, want_letters, have_letters, autojunk=False).get_matching_blocks()
    return max(by_word, sum(b.size for b in blocks if b.size >= MIN_LETTER_RUN) / len(want_letters))


def transcript_problems(transcript: str, narration: str, minimum: float = MIN_TRANSCRIPT_OVERLAP) -> list[str]:
    """FR-QA-3."""
    overlap = transcript_overlap(transcript, narration)
    return [] if overlap >= minimum else [f"captions match the script only {overlap:.0%} (need {minimum:.0%})"]


def content_problems(
    caption: str,
    has_affiliate: bool,
    text_to_scan: str,
    banned: list[str],
    recording_share: float,
    min_share: float,
) -> list[str]:
    """FR-QA-4: disclosure, banned words, and real demo share (C-4)."""
    problems: list[str] = []
    if has_affiliate and DISCLOSURE.lower() not in caption.lower():
        problems.append("affiliate link without disclosure")
    hits = find_banned(text_to_scan, banned)
    if hits:
        problems.append(f"banned words: {', '.join(hits)}")
    if recording_share < min_share:
        problems.append(f"screen recording fills {recording_share:.0%} of the runtime (need {min_share:.0%})")
    return problems
