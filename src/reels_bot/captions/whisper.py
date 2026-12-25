"""Word-level captions with faster-whisper on CPU (FR-RND-1)."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path
from typing import Any

from reels_bot.interfaces import Word
from reels_bot.ops.proc import NO_WINDOW

SAMPLE_RATE = 16_000  # what Whisper models expect
DECODE_TIMEOUT_S = 300


class CaptionError(RuntimeError):
    pass


def decode_audio(path: Path, ffmpeg: str = "ffmpeg") -> Any:
    """Decode any audio file to 16 kHz mono float32 samples with FFmpeg.

    faster-whisper's own decoder calls PyAV with arguments newer PyAV releases removed,
    so the samples are handed to it directly instead of a file path.
    """
    import numpy as np

    exe = shutil.which(ffmpeg) or ffmpeg
    args = [exe, "-nostdin", "-v", "error", "-i", str(path), "-f", "s16le", "-ac", "1", "-ar", str(SAMPLE_RATE), "-"]
    try:
        result = subprocess.run(
            args, capture_output=True, timeout=DECODE_TIMEOUT_S, check=False, creationflags=NO_WINDOW
        )
    except FileNotFoundError as exc:
        raise CaptionError("ffmpeg is not installed or not on PATH") from exc
    if result.returncode != 0:
        raise CaptionError(f"ffmpeg could not decode {path.name}: {result.stderr.decode(errors='replace')[-500:]}")
    if not result.stdout:
        raise CaptionError(f"{path.name} contains no audio")
    return np.frombuffer(result.stdout, dtype=np.int16).astype(np.float32) / 32768.0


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
        samples = decode_audio(audio)
        segments, _info = self._get().transcribe(samples, language="en", word_timestamps=True, vad_filter=False)
        words: list[Word] = []
        for segment in segments:
            for w in segment.words or []:
                text = str(w.word).strip()
                if text:
                    words.append(Word(text, round(float(w.start), 3), round(float(w.end), 3)))
        return words
