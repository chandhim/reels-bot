"""Turns the transcriber's word times into captions that use the script's own words.

The transcriber hears the timing well but misspells product names; the script is what was really said.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass
from difflib import SequenceMatcher
from typing import Any

from reels_bot.interfaces import Word

MIN_MATCH = 0.6  # below this the voice and the script do not belong together; keep what was heard
MAX_WORDS = 3
MAX_CHARS = 18
_BREAK = re.compile(r"[.,!?;:]$")


@dataclass(frozen=True)
class CaptionWord:
    text: str
    start: float
    end: float
    segment: int  # 0 hook, 1-3 points, 4 call to action
    group: int  # words shown together share a number

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


def _spread(tokens: list[str], start: float, end: float) -> list[tuple[float, float]]:
    """Share a time span between words by their length."""
    total = sum(len(t) + 1 for t in tokens)
    times, cursor = [], start
    for token in tokens:
        width = (end - start) * (len(token) + 1) / total
        times.append((cursor, cursor + width))
        cursor += width
    return times


def align(words: list[Word], script_words: list[str]) -> list[Word]:
    """The script's words with the times at which they were heard."""
    heard = [_norm(w.text) for w in words]
    matcher = SequenceMatcher(None, heard, [_norm(w) for w in script_words], autojunk=False)
    if not words or not script_words or matcher.ratio() < MIN_MATCH:
        return []
    out: list[Word] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        tokens = script_words[j1:j2]
        if tag == "equal":
            out.extend(Word(t, w.start_s, w.end_s) for t, w in zip(tokens, words[i1:i2], strict=True))
        elif tokens:
            start = words[i1].start_s if i1 < i2 else (words[i1 - 1].end_s if i1 else 0.0)
            end = words[i2 - 1].end_s if i1 < i2 else (words[i1].start_s if i1 < len(words) else start)
            out.extend(
                Word(t, round(a, 3), round(b, 3)) for t, (a, b) in zip(tokens, _spread(tokens, start, end), strict=True)
            )
    return out


def _segment_at(word: Word, starts: list[float]) -> int:
    middle = (word.start_s + word.end_s) / 2
    return max((i for i, s in enumerate(starts) if s <= middle), default=0)


def build_captions(words: list[Word], segments: list[str], starts: list[float]) -> list[CaptionWord]:
    """Words with their part of the script, grouped into short phrases that never run over a sentence end."""
    owners = [i for i, text in enumerate(segments) for _ in text.split()]
    aligned = align(words, " ".join(segments).split())
    pairs = list(zip(aligned, owners, strict=True)) if aligned else [(w, _segment_at(w, starts)) for w in words]
    out: list[CaptionWord] = []
    group, count, chars = 0, 0, 0
    for word, segment in pairs:
        if out and (
            segment != out[-1].segment
            or count >= MAX_WORDS
            or chars + len(word.text) > MAX_CHARS
            or _BREAK.search(out[-1].text)
        ):
            group, count, chars = group + 1, 0, 0
        out.append(CaptionWord(word.text, word.start_s, word.end_s, segment, group))
        count, chars = count + 1, chars + len(word.text) + 1
    return out
