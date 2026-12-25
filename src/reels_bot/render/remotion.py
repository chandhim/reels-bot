"""Render with Remotion from Python (FR-RND-2, FR-RND-4..6)."""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import subprocess
import threading
from collections import deque
from collections.abc import Callable
from pathlib import Path
from typing import Any

from reels_bot.captions.align import CaptionWord
from reels_bot.formats import FORMATS
from reels_bot.ops.proc import kill_tree
from reels_bot.render.timeline import Timeline

FPS = 30
WIDTH, HEIGHT = 1080, 1920
MUSIC_EXTS = {".mp3", ".wav", ".m4a", ".ogg", ".aac"}
MUSIC_LUFS = -16.0  # every track is brought to the voice's own level first
MUSIC_VOLUME = 0.16  # then played about 16 dB under it (FR-RND-5)
THUMBNAIL = "Thumbnail"  # Remotion composition id
RENDER_TIMEOUT_S = 1200
LOAD_TIMEOUT_MS = 120_000  # one frame's footage; Remotion's own 30 s is too short while the computer is busy
# FR-RND-4: captions never in the bottom 20% or the right 15%.
SAFE_ZONE = {"bottomPct": 20, "rightPct": 15, "captionTopPct": 65, "captionLeftPct": 6}


_FRAMES = re.compile(r"(Rendered|Encoded) (?:frames )?(\d+)/(\d+)")
ENCODE_SHARE = 0.1  # drawing frames is about 90% of the work, encoding the rest
OUTPUT_TAIL_LINES = 40


class RenderError(RuntimeError):
    pass


def parse_progress(line: str) -> tuple[float, str] | None:
    """Turn a Remotion progress line into (fraction done, text)."""
    match = _FRAMES.search(line)
    if match is None or int(match.group(3)) == 0:
        return None
    done, total = int(match.group(2)), int(match.group(3))
    part = done / total
    if match.group(1) == "Rendered":
        return part * (1 - ENCODE_SHARE), f"Drawing frame {done} of {total}"
    return 1 - ENCODE_SHARE + part * ENCODE_SHARE, f"Encoding frame {done} of {total}"


def pick_music(music_dir: Path, recent: list[str], rng: random.Random | None = None) -> Path | None:
    """A track not used in the last 5 videos (FR-RND-5)."""
    tracks = sorted(p for p in music_dir.glob("*") if p.suffix.lower() in MUSIC_EXTS)
    if not tracks:
        return None
    fresh = [t for t in tracks if t.name not in set(recent[-5:])] or tracks
    return (rng or random.Random()).choice(fresh)


def build_props(
    fmt: str,
    timeline: Timeline,
    captions: list[CaptionWord],
    voice_src: str,
    music_src: str | None,
    tools: list[dict[str, str]],
    brand: str = "",
    headline: str = "",
) -> dict[str, Any]:
    return {
        "format": fmt,
        "fps": FPS,
        "width": WIDTH,
        "height": HEIGHT,
        "durationInFrames": max(1, round(timeline.duration_s * FPS)),
        "voice": voice_src,
        "music": music_src,
        "musicVolume": MUSIC_VOLUME,
        "shots": timeline.to_props(),
        "captions": [c.to_dict() for c in captions],
        "tools": tools,
        "brand": brand,
        "thumbnail": {"headline": headline, "covers": timeline.covers},
        "safeZone": SAFE_ZONE,
    }


class RemotionRenderer:
    def __init__(self, project_dir: Path) -> None:
        self.project_dir = project_dir

    def render(
        self,
        composition: str,
        props_path: Path,
        out_path: Path,
        on_progress: Callable[[float, str], None] | None = None,
    ) -> None:
        options = ["--codec=h264", "--audio-codec=aac", "--crf=18", "--jpeg-quality=95"]
        self._run("render", composition, props_path, out_path, options, on_progress)

    def still(self, composition: str, props_path: Path, out_path: Path) -> None:
        """Draw one picture, such as the thumbnail."""
        self._run("still", composition, props_path, out_path, ["--image-format=jpeg", "--jpeg-quality=90"])

    def _run(
        self,
        command: str,
        composition: str,
        props_path: Path,
        out_path: Path,
        options: list[str],
        on_progress: Callable[[float, str], None] | None = None,
    ) -> None:
        npx = shutil.which("npx") or shutil.which("npx.cmd")
        if not npx:
            raise RenderError("npx is not on PATH; install Node 20+")
        args = [
            npx,
            "remotion",
            command,
            "src/index.ts",
            composition,
            str(out_path.resolve()),
            f"--props={props_path.resolve()}",
            f"--public-dir={props_path.parent.resolve()}",
            *options,
            f"--timeout={LOAD_TIMEOUT_MS}",
            "--log=info",
        ]
        proc = subprocess.Popen(
            args,
            cwd=self.project_dir,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            start_new_session=os.name != "nt",
        )
        timed_out = threading.Event()

        def stop() -> None:
            timed_out.set()
            kill_tree(proc)

        timer = threading.Timer(RENDER_TIMEOUT_S, stop)
        timer.start()
        tail: deque[str] = deque(maxlen=OUTPUT_TAIL_LINES)
        try:
            for line in proc.stdout or ():
                step = parse_progress(line)
                if step is None:
                    tail.append(line.rstrip())
                elif on_progress is not None:
                    on_progress(*step)
            code = proc.wait()
        finally:
            timer.cancel()
            kill_tree(proc)
        if timed_out.is_set():
            raise RenderError(f"Remotion render timed out after {RENDER_TIMEOUT_S // 60} minutes")
        if code != 0:
            raise RenderError("Remotion render failed: " + "\n".join(tail)[-1500:])


def composition_for(fmt: str) -> str:
    return FORMATS[fmt].composition


def write_props(path: Path, props: dict[str, Any]) -> None:
    path.write_text(json.dumps(props, indent=2), encoding="utf-8")
