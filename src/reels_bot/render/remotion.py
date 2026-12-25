"""Render with Remotion from Python (FR-RND-2, FR-RND-4..6)."""

from __future__ import annotations

import json
import random
import shutil
import subprocess
from pathlib import Path
from typing import Any

from reels_bot.formats import FORMATS
from reels_bot.interfaces import Word
from reels_bot.render.captions import caption_groups
from reels_bot.render.timeline import Timeline

FPS = 30
WIDTH, HEIGHT = 1080, 1920
MUSIC_EXTS = {".mp3", ".wav", ".m4a", ".ogg", ".aac"}
MUSIC_VOLUME = 0.1  # about -20 dB under the voice (FR-RND-5)
RENDER_TIMEOUT_S = 1200
# FR-RND-4: captions never in the bottom 20% or the right 15%.
SAFE_ZONE = {"bottomPct": 20, "rightPct": 15, "captionTopPct": 64, "captionLeftPct": 6}


class RenderError(RuntimeError):
    pass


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
    words: list[Word],
    voice_src: str,
    music_src: str | None,
    tools: list[dict[str, str]],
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
        "captions": caption_groups(
            [{"text": w.text, "start": w.start_s, "end": w.end_s} for w in words], big_text_spans(timeline)
        ),
        "tools": tools,
        "safeZone": SAFE_ZONE,
    }


def big_text_spans(timeline: Timeline) -> list[tuple[float, float]]:
    """Times when the hook or CTA is on screen as big text (shots with no point index, not split screens)."""
    return [(s.start, s.end) for s in timeline.shots if s.point_index is None and s.kind != "split"]


class RemotionRenderer:
    def __init__(self, project_dir: Path) -> None:
        self.project_dir = project_dir

    def render(self, composition: str, props_path: Path, out_path: Path) -> None:
        npx = shutil.which("npx") or shutil.which("npx.cmd")
        if not npx:
            raise RenderError("npx is not on PATH; install Node 20+")
        public_dir = props_path.parent
        args = [
            npx,
            "remotion",
            "render",
            "src/index.ts",
            composition,
            str(out_path.resolve()),
            f"--props={props_path.resolve()}",
            f"--public-dir={public_dir.resolve()}",
            "--codec=h264",
            "--audio-codec=aac",
            "--crf=17",
            "--x264-preset=slow",
            "--log=error",
        ]
        try:
            result = subprocess.run(
                args,
                cwd=self.project_dir,
                capture_output=True,
                text=True,
                timeout=RENDER_TIMEOUT_S,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise RenderError("Remotion render timed out") from exc
        if result.returncode != 0:
            raise RenderError(f"Remotion render failed: {(result.stderr or result.stdout)[-1500:]}")


def composition_for(fmt: str) -> str:
    return FORMATS[fmt].composition


def write_props(path: Path, props: dict[str, Any]) -> None:
    path.write_text(json.dumps(props, indent=2), encoding="utf-8")
