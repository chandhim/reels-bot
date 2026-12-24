"""Voiceover with Kokoro TTS, run locally (FR-VOI-1..3)."""

from __future__ import annotations

import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from reels_bot.interfaces import TTS, Media

SAMPLE_RATE = 24_000  # Kokoro output rate
GAP_S = 0.25  # pause between segments


def pick_voice(voices: list[str], recent: list[str]) -> str:
    """Round-robin through the configured voices; never the same voice 3 times in a row."""
    if not voices:
        raise ValueError("no voices configured")
    if not recent or recent[-1] not in voices:
        choice = voices[0]
    else:
        choice = voices[(voices.index(recent[-1]) + 1) % len(voices)]
    if len(voices) > 1 and len(recent) >= 2 and recent[-1] == recent[-2] == choice:
        choice = next(v for v in voices if v != choice)
    return choice


def write_silence(path: Path, seconds: float, rate: int = SAMPLE_RATE) -> None:
    frames = int(seconds * rate)
    with wave.open(str(path), "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x00\x00" * frames)


@dataclass(frozen=True)
class SegmentTiming:
    index: int
    kind: str  # hook | point | cta
    text: str
    start_s: float
    end_s: float


@dataclass(frozen=True)
class Voiceover:
    path: Path
    duration_s: float
    segments: list[SegmentTiming]


def segment_kind(index: int, total: int) -> str:
    if index == 0:
        return "hook"
    return "cta" if index == total - 1 else "point"


def make_voiceover(
    tts: TTS,
    media: Media,
    segments: list[str],
    voice: str,
    out_dir: Path,
    on_segment: Callable[[int, int], None] | None = None,
) -> Voiceover:
    """Synthesize each segment, join with short gaps, normalise to -16 LUFS, return timings (FR-VOI-1..3)."""
    out_dir.mkdir(parents=True, exist_ok=True)
    parts: list[Path] = []
    timings: list[SegmentTiming] = []
    gap = out_dir / "gap.wav"
    write_silence(gap, GAP_S)
    cursor = 0.0
    for i, text in enumerate(segments):
        if on_segment is not None:
            on_segment(i, len(segments))
        seg_path = out_dir / f"seg_{i}.wav"
        duration = tts.synthesize(text, voice, seg_path)
        timings.append(
            SegmentTiming(i, segment_kind(i, len(segments)), text, round(cursor, 3), round(cursor + duration, 3))
        )
        parts.append(seg_path)
        cursor += duration
        if i < len(segments) - 1:
            parts.append(gap)
            cursor += GAP_S
    joined = out_dir / "voice_raw.wav"
    media.concat_audio(parts, joined)
    final = out_dir / "voice.wav"
    media.loudnorm(joined, final, -16.0)
    return Voiceover(final, round(cursor, 3), timings)


class KokoroTTS:
    def __init__(self, lang_code: str = "a") -> None:
        self.lang_code = lang_code
        self._pipeline: Any = None

    def _get(self) -> Any:
        if self._pipeline is None:
            from kokoro import KPipeline

            self._pipeline = KPipeline(lang_code=self.lang_code)
        return self._pipeline

    def synthesize(self, text: str, voice: str, out_path: Path) -> float:
        import numpy as np
        import soundfile as sf

        chunks = [audio for _, _, audio in self._get()(text, voice=voice) if audio is not None]
        if not chunks:
            raise RuntimeError(f"Kokoro produced no audio for voice {voice}")
        audio = np.concatenate([np.asarray(c, dtype="float32") for c in chunks])
        sf.write(str(out_path), audio, SAMPLE_RATE, subtype="PCM_16")
        return float(len(audio) / SAMPLE_RATE)
