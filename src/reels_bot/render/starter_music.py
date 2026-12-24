"""Six calm background tracks, computed from scratch, so videos have music with nobody's rights attached.

Tracks the owner puts in assets/music/ are used in the same rotation; nothing here overwrites a file.
"""

from __future__ import annotations

import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np
from numpy.typing import NDArray

Sound = NDArray[np.float64]

RATE = 44100
BARS = 16
BEATS_PER_BAR = 4
PEAK = 0.8
_MAJOR = (0, 2, 4, 5, 7, 9, 11)
_MINOR = (0, 2, 3, 5, 7, 8, 10)
_BASS_OCTAVE = -12


@dataclass(frozen=True)
class Recipe:
    name: str
    bpm: int
    root: int  # MIDI note
    scale: tuple[int, ...]
    chords: tuple[int, ...]  # scale steps, one chord a bar
    melody: tuple[int, ...]  # chord notes played on the eighths; -1 rests
    seed: int


RECIPES = (
    Recipe("clear-morning", 96, 60, _MAJOR, (0, 4, 5, 3), (0, 2, 1, 2, 3, 2, 1, 2), 1),
    Recipe("night-shift", 88, 57, _MINOR, (0, 5, 2, 6), (0, -1, 2, 1, -1, 2, 3, -1), 2),
    Recipe("paper-planes", 104, 62, _MAJOR, (0, 5, 3, 4), (0, 1, 2, 3, 2, 1, 2, 1), 3),
    Recipe("soft-focus", 80, 65, _MAJOR, (3, 4, 2, 5), (0, -1, 1, -1, 2, -1, 3, 1), 4),
    Recipe("city-lights", 100, 55, _MINOR, (0, 3, 5, 4), (3, 2, 1, 2, 0, 2, 1, -1), 5),
    Recipe("open-window", 92, 58, _MAJOR, (0, 2, 3, 4), (2, 1, 0, 1, 2, 3, -1, 1), 6),
)


def _note(recipe: Recipe, step: int) -> float:
    """Frequency of a step of the scale."""
    octave, degree = divmod(step, len(recipe.scale))
    return float(440.0 * 2 ** ((recipe.root + 12 * octave + recipe.scale[degree] - 69) / 12))


def _tone(freq: float, seconds: float, harmonics: tuple[float, ...], attack: float, decay: float) -> Sound:
    t = np.arange(int(seconds * RATE)) / RATE
    wave_sum: Sound = np.zeros_like(t)
    for i, level in enumerate(harmonics, start=1):
        wave_sum = wave_sum + level * np.sin(2 * np.pi * freq * i * t)
    release = np.clip((seconds - t) / 0.08, 0, 1)  # reach zero before the note is cut
    shaped: Sound = wave_sum * np.clip(t / attack, 0, 1) * np.exp(-t / decay) * release
    return shaped


def _kick() -> Sound:
    t = np.arange(int(0.3 * RATE)) / RATE
    sound: Sound = np.sin(2 * np.pi * (48 * t + 6 * (1 - np.exp(-t * 28)))) * np.exp(-t * 14)
    return sound


def _hat(rng: np.random.Generator) -> Sound:
    t = np.arange(int(0.06 * RATE)) / RATE
    noise = np.diff(rng.standard_normal(len(t) + 1))
    sound: Sound = noise * np.exp(-t * 70) * 0.25
    return sound


def _placed(length: int, sound: Sound, start_s: float, gain: float, pan: float) -> tuple[Sound, NDArray[np.int64]]:
    """The sound as stereo, and where it goes. Tails wrap to the start, which makes the loop seamless."""
    where = (int(start_s * RATE) + np.arange(len(sound))) % length
    return gain * sound[:, None] * np.array([1 - pan, 1 + pan]), where


def compose(recipe: Recipe) -> Sound:
    """One seamless loop of about 40 seconds, as stereo samples between -1 and 1."""
    rng = np.random.default_rng(recipe.seed)
    beat = 60 / recipe.bpm
    bar = beat * BEATS_PER_BAR
    length = int(BARS * bar * RATE)
    parts: list[tuple[Sound, NDArray[np.int64]]] = []
    for n in range(BARS):
        start = n * bar
        chord = recipe.chords[n % len(recipe.chords)]
        notes = [_note(recipe, chord + s) for s in (0, 2, 4, 7)]
        for i, freq in enumerate(notes[:3]):
            pad = _tone(freq, bar + 0.6, (1, 0.35, 0.12), 0.35, 6.0)
            parts.append(_placed(length, pad, start, 0.13, (i - 1) * 0.35))
        bass = _tone(notes[0] * 2 ** (_BASS_OCTAVE / 12), beat * 1.6, (1, 0.4, 0.15), 0.02, 0.9)
        parts += [_placed(length, bass, start + b * beat, 0.26, 0.0) for b in (0, 2)]
        for i, pick in enumerate(recipe.melody):
            if pick >= 0:
                pluck = _tone(notes[pick] * 2, 0.9, (1, 0.5, 0.22, 0.1), 0.005, 0.22)
                parts.append(_placed(length, pluck, start + i * beat / 2, 0.13, 0.4 if i % 2 else -0.4))
        parts += [_placed(length, _kick(), start + b * beat, 0.4, 0.0) for b in (0, 2)]
        parts += [_placed(length, _hat(rng), start + (b + 0.5) * beat, 0.16, 0.2) for b in range(BEATS_PER_BAR)]
    mix: Sound = np.zeros((length, 2))
    for sound, where in parts:
        mix[where] += sound  # a local buffer; copying it for every note would take minutes
    scaled: Sound = mix / np.abs(mix).max() * PEAK
    return scaled


def add_starter_music(folder: Path) -> list[Path]:
    """Write the starter tracks that are not there yet and return them."""
    folder.mkdir(parents=True, exist_ok=True)
    made = []
    for recipe in RECIPES:
        path = folder / f"starter-{recipe.name}.wav"
        if path.exists():
            continue
        samples = (compose(recipe) * 32767).astype("<i2")
        partial = path.with_suffix(".part")
        with wave.open(str(partial), "wb") as f:
            f.setnchannels(2)
            f.setsampwidth(2)
            f.setframerate(RATE)
            f.writeframes(samples.tobytes())
        partial.replace(path)
        made.append(path)
    return made
