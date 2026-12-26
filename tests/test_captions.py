"""Captions use the script's spelling with the transcriber's timing."""

from __future__ import annotations

from itertools import pairwise

from reels_bot.captions.align import build_captions
from reels_bot.interfaces import Word

SEGMENTS = ["Stop losing files.", "Nanocodec shrinks them by twenty percent, fast.", "Follow for more."]
STARTS = [0.0, 1.5, 5.0]


def _heard(text: str) -> list[Word]:
    return [Word(w, i * 0.4, i * 0.4 + 0.35) for i, w in enumerate(text.split())]


def test_product_names_are_spelled_like_the_script() -> None:
    words = _heard("Stop losing files. Nano codec shrinks them by 20% fast. Follow for more.")
    captions = build_captions(words, SEGMENTS, STARTS)
    assert [c.text for c in captions] == " ".join(SEGMENTS).split()
    assert all(a.start <= a.end <= b.start + 0.01 for a, b in pairwise(captions))
    name = next(c for c in captions if c.text == "Nanocodec")
    assert (name.segment, name.start, name.end) == (1, 1.2, 1.95)


def test_phrases_are_short_and_stop_at_sentence_ends() -> None:
    captions = build_captions(_heard(" ".join(SEGMENTS)), SEGMENTS, STARTS)
    groups: dict[int, list[str]] = {}
    for c in captions:
        groups.setdefault(c.group, []).append(c.text)
    assert all(len(g) <= 3 for g in groups.values())
    assert not any(w[-1] in ".,!?" for g in groups.values() for w in g[:-1])


def test_unrelated_transcript_is_shown_as_heard() -> None:
    captions = build_captions(_heard("completely different words were spoken here instead"), SEGMENTS, STARTS)
    assert captions[0].text == "completely" and captions[-1].segment == 1


def test_no_words_gives_no_captions() -> None:
    assert build_captions([], SEGMENTS, STARTS) == []
