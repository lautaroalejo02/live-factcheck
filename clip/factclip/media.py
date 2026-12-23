"""ffprobe and ffmpeg helpers. Both must be on PATH (`brew install ffmpeg`)."""

from __future__ import annotations

import json
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path


class MediaError(RuntimeError):
    pass


def require(tool: str) -> str:
    path = shutil.which(tool)
    if not path:
        raise MediaError(f"{tool} not found on PATH. Install it with: brew install ffmpeg")
    return path


@dataclass(frozen=True)
class MediaInfo:
    width: int
    height: int
    duration_ms: int
    fps: float
    has_audio: bool
    rotation: int = 0

    @property
    def display_size(self) -> tuple[int, int]:
        """Width and height as the video is shown, after its rotation metadata."""

        if self.rotation % 180:
            return self.height, self.width
        return self.width, self.height


def _rotation(stream: dict) -> int:
    for side in stream.get("side_data_list") or []:
        if "rotation" in side:
            try:
                return int(float(side["rotation"])) % 360
            except (TypeError, ValueError):
                return 0
    tags = stream.get("tags") or {}
    try:
        return int(tags.get("rotate", 0)) % 360
    except (TypeError, ValueError):
        return 0


def _fps(rate: str) -> float:
    try:
        num, _, den = rate.partition("/")
        value = float(num) / float(den or 1)
    except (ValueError, ZeroDivisionError):
        return 30.0
    return value if value > 0 else 30.0


def probe(path: str | Path) -> MediaInfo:
    ffprobe = require("ffprobe")
    if not Path(path).is_file():
        raise MediaError(f"video not found: {path}")
    result = subprocess.run(
        [ffprobe, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise MediaError(f"ffprobe could not read {path}: {result.stderr.strip()[:300]}")
    data = json.loads(result.stdout or "{}")
    streams = data.get("streams") or []
    video = next((stream for stream in streams if stream.get("codec_type") == "video"), None)
    if video is None:
        raise MediaError(f"{path} has no video stream")
    duration = float(data.get("format", {}).get("duration") or video.get("duration") or 0)
    if duration <= 0:
        raise MediaError(f"{path} has no duration")
    return MediaInfo(
        width=int(video["width"]),
        height=int(video["height"]),
        duration_ms=round(duration * 1000),
        fps=_fps(video.get("avg_frame_rate") or video.get("r_frame_rate") or "30/1"),
        has_audio=any(stream.get("codec_type") == "audio" for stream in streams),
        rotation=_rotation(video),
    )


def probe_audio(path: str | Path) -> MediaInfo:
    """An audio-only file (a recorded narration): duration and whether it has sound. No picture."""

    ffprobe = require("ffprobe")
    if not Path(path).is_file():
        raise MediaError(f"audio not found: {path}")
    result = subprocess.run(
        [ffprobe, "-v", "error", "-print_format", "json", "-show_streams", "-show_format", str(path)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise MediaError(f"ffprobe could not read {path}: {result.stderr.strip()[:300]}")
    data = json.loads(result.stdout or "{}")
    streams = data.get("streams") or []
    audio = next((stream for stream in streams if stream.get("codec_type") == "audio"), None)
    duration = float(data.get("format", {}).get("duration") or (audio or {}).get("duration") or 0)
    return MediaInfo(width=0, height=0, duration_ms=round(duration * 1000), fps=30.0, has_audio=audio is not None and duration > 0)


def extract_audio(video: str | Path, out: str | Path) -> Path:
    """16 kHz mono 16-bit WAV: small to upload and enough for speech recognition."""

    ffmpeg = require("ffmpeg")
    target = Path(out)
    result = subprocess.run(
        [ffmpeg, "-y", "-v", "error", "-i", str(video), "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le", str(target)],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        raise MediaError(f"ffmpeg could not extract audio: {result.stderr.strip()[:300]}")
    return target
