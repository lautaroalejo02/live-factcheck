"""Stage 3: video + `cards.json` -> vertical 1080x1920 mp4. Never calls an API.

How a video is made:
1. `timeline.build_timeline` decides the layout and every card time.
2. Headless Chrome loads `scene/scene.html` (transparent background), and for each
   frame that can differ from the one before (`timeline.frames_to_capture`) the
   scene is set to that frame's time and captured as a PNG with alpha.
3. ffmpeg scales/crops the source onto the 1080x1920 canvas, holds its last frame
   for the end card, lays the PNG sequence over it (an ffconcat list gives each
   PNG its duration), and keeps the original audio, padded with silence.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from factclip.cards import CardsFile, load_cards
from factclip.chrome import Chrome
from factclip.media import MediaError, MediaInfo, probe, require
from factclip.timeline import CANVAS_H, CANVAS_W, Layout, Timeline, build_timeline, frames_to_capture

BACKGROUND = "0x0b1020"


class RenderRefused(RuntimeError):
    pass


@dataclass
class RenderStats:
    frames_total: int
    frames_captured: int
    capture_s: float
    encode_s: float
    output: Path


def scene_path() -> Path:
    return Path(str(files("factclip").joinpath("scene/scene.html")))


def check_ready(cards: CardsFile, *, draft: bool) -> None:
    pending = cards.unreviewed()
    if pending and not draft:
        ids = ", ".join(card.id for card in pending)
        raise RenderRefused(
            f"cards not reviewed: {ids}. Read them (factclip review), fix or drop what is wrong, "
            "set \"reviewed\": true, or render a watermarked draft with --draft."
        )


def video_filter(layout: Layout, fps: int, hold_s: float) -> str:
    v = layout.video
    if layout.mode == "fill":
        place = f"scale={v.w}:{v.h}:flags=lanczos,setsar=1,crop={CANVAS_W}:{CANVAS_H}:{-v.x}:{-v.y}"
    else:
        place = f"scale={v.w}:{v.h}:flags=lanczos,setsar=1,pad={CANVAS_W}:{CANVAS_H}:{v.x}:{v.y}:color={BACKGROUND}"
    return f"fps={fps},{place},tpad=stop_mode=clone:stop_duration={hold_s:.3f},format=yuv420p"


def concat_list(captured: list[int], frame_count: int, fps: int, frame_name: Callable[[int], str]) -> str:
    """An ffconcat script that shows each captured PNG until the next captured frame."""

    lines = ["ffconcat version 1.0"]
    for position, index in enumerate(captured):
        following = captured[position + 1] if position + 1 < len(captured) else frame_count
        lines.append(f"file '{frame_name(index)}'")
        lines.append(f"duration {(following - index) / fps:.6f}")
    # The concat demuxer ignores the last duration unless the last file is repeated.
    lines.append(f"file '{frame_name(captured[-1])}'")
    return "\n".join(lines) + "\n"


def ffmpeg_command(
    video: Path,
    concat: Path,
    out: Path,
    timeline: Timeline,
    media: MediaInfo,
    *,
    crf: int = 20,
    preset: str = "medium",
) -> list[str]:
    ffmpeg = require("ffmpeg")
    duration_s = timeline.duration_ms / 1000
    total_s = timeline.total_ms / 1000
    hold_s = total_s - duration_s
    fps = timeline.fps
    command = [ffmpeg, "-y", "-v", "error", "-stats", "-t", f"{duration_s:.3f}", "-i", str(video)]
    command += ["-f", "concat", "-safe", "0", "-i", str(concat)]
    filters = [
        f"[0:v]{video_filter(timeline.layout, fps, hold_s)}[base]",
        f"[1:v]fps={fps},format=rgba[ov]",
        "[base][ov]overlay=0:0:eof_action=repeat:format=auto,format=yuv420p[v]",
    ]
    if media.has_audio:
        filters.append(f"[0:a]aresample=48000,apad=whole_dur={total_s:.3f}[a]")
    else:
        command += ["-f", "lavfi", "-t", f"{total_s:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
        filters.append("[2:a]anull[a]")
    command += ["-filter_complex", ";".join(filters), "-map", "[v]", "-map", "[a]"]
    command += [
        "-t", f"{total_s:.3f}",
        "-r", str(fps),
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
        "-profile:v", "high", "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
        "-movflags", "+faststart",
        str(out),
    ]
    return command


def capture_frames(timeline: Timeline, frames_dir: Path, *, log: Callable[[str], None] = print) -> list[int]:
    captured = frames_to_capture(timeline)
    scene = json.dumps(timeline.to_scene(), ensure_ascii=False)
    with Chrome(CANVAS_W, CANVAS_H) as chrome:
        chrome.open(scene_path())
        chrome.evaluate(f"window.__scene.init({scene})")
        step = max(1, len(captured) // 10)
        for position, index in enumerate(captured):
            ms = index * 1000 / timeline.fps
            chrome.evaluate(f"window.__scene.setTime({ms:.3f})")
            chrome.screenshot(frames_dir / frame_name(index))
            if position % step == 0:
                log(f"  frame {position + 1}/{len(captured)} (t={ms / 1000:.2f}s)")
    return captured


def frame_name(index: int) -> str:
    return f"f{index:06d}.png"


def render(
    video: Path,
    cards_path: Path,
    out: Path,
    *,
    draft: bool = False,
    keep_frames: Path | None = None,
    crf: int = 20,
    preset: str = "medium",
    log: Callable[[str], None] = print,
) -> RenderStats:
    cards = load_cards(cards_path)
    check_ready(cards, draft=draft)
    media = probe(video)
    width, height = media.display_size
    if (width, height) != (cards.video.width, cards.video.height):
        log(f"note: video is {width}x{height}, cards.json says {cards.video.width}x{cards.video.height}; using the video")
        cards.video.width, cards.video.height = width, height
    if abs(media.duration_ms - cards.video.duration_ms) > 500:
        raise MediaError(
            f"video is {media.duration_ms} ms long but cards.json was made for {cards.video.duration_ms} ms; "
            "is this the same clip?"
        )
    cards.video.duration_ms = min(cards.video.duration_ms, media.duration_ms)
    timeline = build_timeline(cards, draft=draft or bool(cards.unreviewed()))
    out.parent.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="factclip-frames-") as tmp:
        frames_dir = keep_frames or Path(tmp)
        frames_dir.mkdir(parents=True, exist_ok=True)
        log(f"capturing overlay frames ({timeline.layout.mode} layout)")
        started = time.monotonic()
        captured = capture_frames(timeline, frames_dir, log=log)
        capture_s = time.monotonic() - started
        concat = frames_dir / "frames.ffconcat"
        concat.write_text(concat_list(captured, timeline.frame_count, timeline.fps, frame_name), encoding="utf-8")
        log(f"captured {len(captured)} of {timeline.frame_count} frames in {capture_s:.1f}s; encoding")
        started = time.monotonic()
        result = subprocess.run(ffmpeg_command(video, concat, out, timeline, media, crf=crf, preset=preset), capture_output=True, text=True)
        encode_s = time.monotonic() - started
        if result.returncode != 0:
            raise MediaError(f"ffmpeg failed: {result.stderr.strip()[-800:]}")
    return RenderStats(timeline.frame_count, len(captured), capture_s, encode_s, out)
