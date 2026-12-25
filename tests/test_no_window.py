"""Helper programs must stay hidden: closing a visible FFmpeg window kills it and fails the video."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from reels_bot import doctor, media
from reels_bot.captions import whisper
from reels_bot.ops import tokens

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@pytest.mark.skipif(not NO_WINDOW, reason="console windows only exist on Windows")
@pytest.mark.parametrize(
    "launch",
    [
        lambda: media._run(["ffprobe"]),
        lambda: whisper.decode_audio(Path("voice.wav")),
        lambda: doctor._version(["python"]),
        lambda: tokens.restrict_to_owner(Path("token.json")),
    ],
    ids=["media", "whisper", "doctor", "tokens"],
)
def test_helper_program_opens_no_console_window(launch: Callable[[], Any], monkeypatch: pytest.MonkeyPatch) -> None:
    flags: list[int] = []

    def fake_run(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[Any]:
        flags.append(kwargs.get("creationflags", 0))
        output: Any = "" if kwargs.get("text") else b"\0\0"  # one silent sample: decoding no audio is an error
        return subprocess.CompletedProcess(args, 0, output, output)

    monkeypatch.setattr(subprocess, "run", fake_run)

    launch()

    assert flags and all(flag & NO_WINDOW for flag in flags)
