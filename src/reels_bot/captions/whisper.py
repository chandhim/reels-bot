"""Word-level captions with faster-whisper on CPU (FR-RND-1)."""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any

from reels_bot.interfaces import Word
from reels_bot.ops.proc import NO_WINDOW

SAMPLE_RATE = 16_000


def decode_audio(audio: Path) -> Any:
    """Decode to 16 kHz mono float32 with FFmpeg.

    faster-whisper's own decoder uses PyAV with an argument newer PyAV releases removed,
    so we decode ourselves and pass the samples in.
    """
    import numpy as np

    cmd = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-i",
        str(audio),
        "-f",
        "s16le",
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-",
    ]
    out = subprocess.run(cmd, capture_output=True, check=True, timeout=300, creationflags=NO_WINDOW).stdout
    return np.frombuffer(out, dtype=np.int16).astype(np.float32) / 32768.0


class WhisperTranscriber:
    def __init__(self, model_size: str = "small.en") -> None:
        self.model_size = model_size
        self._model: Any = None

    def _get(self) -> Any:
        if self._model is None:
            from faster_whisper import WhisperModel

            self._model = WhisperModel(self.model_size, device="cpu", compute_type="int8")
        return self._model

    def transcribe(self, audio: Path) -> list[Word]:
        segments, _info = self._get().transcribe(
            decode_audio(audio), language="en", word_timestamps=True, vad_filter=False
        )
        words: list[Word] = []
        for segment in segments:
            for w in segment.words or []:
                text = str(w.word).strip()
                if text:
                    words.append(Word(text, round(float(w.start), 3), round(float(w.end), 3)))
        return words
