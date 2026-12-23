"""FFmpeg / ffprobe wrapper (trim, convert, normalise audio, probe)."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from reels_bot.interfaces import ProbeInfo

FPS = 30
WIDTH, HEIGHT = 1080, 1920
FFMPEG_TIMEOUT_S = 900
X264_PRESET = "slow"  # better detail per bit than veryfast; these clips are short
CRF = 17
VERTICAL_FILTER = (
    f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=increase:flags=lanczos,"
    f"crop={WIDTH}:{HEIGHT},fps={FPS},format=yuv420p"
)


class MediaError(RuntimeError):
    pass


def _run(args: list[str], timeout: int = FFMPEG_TIMEOUT_S) -> subprocess.CompletedProcess[str]:
    try:
        result = subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except FileNotFoundError as exc:
        raise MediaError(f"{args[0]} is not installed or not on PATH") from exc
    if result.returncode != 0:
        raise MediaError(f"{Path(args[0]).name} failed: {result.stderr[-800:]}")
    return result


def _fps(rate: str) -> float:
    if "/" in rate:
        num, den = rate.split("/", 1)
        return float(num) / float(den) if float(den) else 0.0
    return float(rate or 0)


class FFmpeg:
    def __init__(self, ffmpeg: str = "ffmpeg", ffprobe: str = "ffprobe") -> None:
        self.ffmpeg = shutil.which(ffmpeg) or ffmpeg
        self.ffprobe = shutil.which(ffprobe) or ffprobe

    def probe(self, path: Path) -> ProbeInfo:
        out = _run([self.ffprobe, "-v", "error", "-show_streams", "-show_format", "-of", "json", str(path)]).stdout
        data = json.loads(out)
        video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), None)
        audio = next((s for s in data.get("streams", []) if s.get("codec_type") == "audio"), None)
        fmt = data.get("format", {})
        return ProbeInfo(
            width=int(video.get("width", 0)) if video else 0,
            height=int(video.get("height", 0)) if video else 0,
            fps=round(_fps(video.get("avg_frame_rate", "0")), 3) if video else 0.0,
            duration_s=float(fmt.get("duration", 0) or 0),
            has_audio=audio is not None,
            size_bytes=int(fmt.get("size", 0) or path.stat().st_size),
            video_codec=str(video.get("codec_name", "")) if video else "",
            audio_codec=str(audio.get("codec_name", "")) if audio else "",
        )

    def duration(self, path: Path) -> float:
        out = _run([self.ffprobe, "-v", "error", "-show_entries", "format=duration", "-of", "json", str(path)]).stdout
        return float(json.loads(out).get("format", {}).get("duration", 0) or 0)

    def to_vertical(self, src: Path, dst: Path, start_s: float = 0.0) -> None:
        """Convert any clip to 1080x1920, 30 fps, H.264, no audio (FR-REC-1)."""
        vf = VERTICAL_FILTER
        _run(
            [
                self.ffmpeg,
                "-y",
                "-ss",
                f"{max(0.0, start_s):.3f}",
                "-i",
                str(src),
                "-an",
                "-vf",
                vf,
                "-c:v",
                "libx264",
                "-preset",
                X264_PRESET,
                "-crf",
                str(CRF),
                "-movflags",
                "+faststart",
                str(dst),
            ]
        )

    def frames_to_video(self, frames: list[tuple[Path, float]], dst: Path) -> None:
        """Join still frames, each shown for its duration, into a 30 fps 1080x1920 H.264 clip."""
        if not frames:
            raise MediaError("no frames to encode")
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as fh:
            for path, seconds in frames:
                fh.write(f"file '{path.resolve().as_posix()}'\nduration {seconds:.6f}\n")
            fh.write(f"file '{frames[-1][0].resolve().as_posix()}'\n")  # concat ignores the last duration otherwise
            list_path = Path(fh.name)
        try:
            _run(
                [
                    self.ffmpeg,
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(list_path),
                    "-t",
                    f"{sum(seconds for _, seconds in frames):.3f}",  # the repeated last frame is only a terminator
                    "-vf",
                    VERTICAL_FILTER,
                    "-c:v",
                    "libx264",
                    "-preset",
                    X264_PRESET,
                    "-crf",
                    str(CRF),
                    "-movflags",
                    "+faststart",
                    str(dst),
                ]
            )
        finally:
            list_path.unlink(missing_ok=True)

    def trim(self, src: Path, dst: Path, max_s: float) -> None:
        vf = VERTICAL_FILTER
        _run(
            [
                self.ffmpeg,
                "-y",
                "-i",
                str(src),
                "-t",
                f"{max_s:.3f}",
                "-an",
                "-vf",
                vf,
                "-c:v",
                "libx264",
                "-preset",
                X264_PRESET,
                "-crf",
                str(CRF + 1),
                str(dst),
            ]
        )

    def concat_audio(self, parts: list[Path], dst: Path) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as fh:
            for part in parts:
                fh.write(f"file '{part.resolve().as_posix()}'\n")
            list_path = Path(fh.name)
        try:
            _run(
                [
                    self.ffmpeg,
                    "-y",
                    "-f",
                    "concat",
                    "-safe",
                    "0",
                    "-i",
                    str(list_path),
                    "-c:a",
                    "pcm_s16le",
                    str(dst),
                ]
            )
        finally:
            list_path.unlink(missing_ok=True)

    def loudnorm(self, src: Path, dst: Path, target_lufs: float = -16.0) -> None:
        """FR-VOI-2: normalise loudness with the loudnorm filter."""
        _run(
            [
                self.ffmpeg,
                "-y",
                "-i",
                str(src),
                "-af",
                f"loudnorm=I={target_lufs}:TP=-1.5:LRA=11",
                "-ar",
                "48000",
                "-c:a",
                "pcm_s16le",
                str(dst),
            ]
        )

    def silences(self, path: Path, min_silence_s: float, noise_db: float = -40.0) -> list[tuple[float, float]]:
        """FR-QA-2: silencedetect, returns (start, end) of each silence."""
        result = _run(
            [
                self.ffmpeg,
                "-hide_banner",
                "-i",
                str(path),
                "-af",
                f"silencedetect=noise={noise_db}dB:d={min_silence_s}",
                "-f",
                "null",
                "-",
            ]
        )
        starts = [float(x) for x in re.findall(r"silence_start: (-?[\d.]+)", result.stderr)]
        ends = [float(x) for x in re.findall(r"silence_end: ([\d.]+)", result.stderr)]
        total = self.duration(path)
        return [(s, ends[i] if i < len(ends) else total) for i, s in enumerate(starts)]

    def sample_frames(self, path: Path, count: int) -> list[bytes]:
        """FR-GATE-1: frames sampled evenly from the render, as JPEG bytes."""
        total = self.duration(path)
        frames: list[bytes] = []
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(count):
                at = total * (i + 0.5) / count
                out = Path(tmp) / f"f{i}.jpg"
                _run(
                    [
                        self.ffmpeg,
                        "-y",
                        "-ss",
                        f"{at:.2f}",
                        "-i",
                        str(path),
                        "-frames:v",
                        "1",
                        "-vf",
                        "scale=540:-2",
                        "-q:v",
                        "4",
                        str(out),
                    ]
                )
                frames.append(out.read_bytes())
        return frames

    def version(self) -> str:
        return _run([self.ffmpeg, "-version"], timeout=30).stdout.splitlines()[0]
