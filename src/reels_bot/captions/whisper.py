"""Word-level captions with faster-whisper on CPU (FR-RND-1)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from reels_bot.interfaces import Word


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
            str(audio), language="en", word_timestamps=True, vad_filter=False
        )
        words: list[Word] = []
        for segment in segments:
            for w in segment.words or []:
                text = str(w.word).strip()
                if text:
                    words.append(Word(text, round(float(w.start), 3), round(float(w.end), 3)))
        return words
