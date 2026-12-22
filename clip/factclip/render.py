"""Stage 3: video + `cards.json` -> vertical 1080x1920 mp4 (+ cover PNG). Never calls an API.

How a video is made:
1. `timeline.build_timeline` decides the layout, the hold, every card frame, the
   caption pages and the sound cues, in integer output frames.
2. Headless Chrome loads the canvas scene. `__scene.changes()` lists the frames
   whose draw list differs from the frame before; only those are captured, by
   several Chrome processes in parallel. Every other frame repeats a capture.
3. ffmpeg normalizes the source to 30 fps, inserts the hold (video: the frame
   before the boundary cloned; audio: silent samples, with 3 ms edge fades),
   places the source on the canvas, applies the punch-in on the held frame,
   holds the last frame for the tail, lays the overlay PNGs over it, draws the
   continuous progress fill, and mixes the synthesized cues under the speech.
4. The cover is the held frame with the scene's cover composition, as a PNG.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from importlib.resources import files
from pathlib import Path

from factclip.cards import CardsFile, load_cards
from factclip.chrome import Chrome
from factclip.media import MediaError, MediaInfo, probe, require
from factclip.sfx import cue_track, write_wav
from factclip.timeline import CANVAS_H, CANVAS_W, DEFAULT_STYLE, STYLES, Layout, Timeline, build_timeline

SHELL = "0x101624"
TARGET_LUFS = -16.0
LIMIT = 0.84  # about -1.5 dBFS sample peak, which keeps true peak under -1 dBTP
PUNCH_FRAMES = 23  # 1 + 0.075 E(V,5) - 0.075 E(V+12,10) is back to 1 at V+22
ACCENTS = {"pulso": (0xA6, 0xC4, 0xFF), "indice": (0x59, 0xED, 0xC4), "noche": (0xDA, 0xB4, 0xFF)}


class RenderRefused(RuntimeError):
    pass


@dataclass
class RenderStats:
    frames_total: int
    frames_captured: int
    capture_s: float
    encode_s: float
    output: Path
    cover: Path | None = None
    workers: int = 1
    warnings: tuple[str, ...] = ()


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


def place_filter(layout: Layout) -> str:
    """Scale the source into its box: crop to the canvas (fill) or keep the box size (stack)."""

    v = layout.video
    scaled = f"scale={v.w}:{v.h}:flags=lanczos,setsar=1"
    if layout.mode == "fill":
        return f"{scaled},crop={CANVAS_W}:{CANVAS_H}:{-v.x}:{-v.y}"
    return scaled


def video_offset(layout: Layout) -> tuple[int, int]:
    """Where the placed source sits on the canvas."""

    if layout.mode == "fill":
        return 0, 0
    return layout.video.x, layout.video.y


def _ease(var: str, start: int, length: int) -> str:
    return f"(1-pow(1-clip(({var}-{start})/{length},0,1),3))"


def video_graph(timeline: Timeline, src: str = "0:v") -> list[str]:
    """Filter chains from the source video to `[base]` (1080x1920, output clock, tail included).

    The base is a solid canvas exactly `total_frames` long with the timed source
    overlaid on it. When the source runs out, overlay repeats its last frame: that
    is the held tail. (A `tpad` clone tail is cut short when it feeds an overlay.)
    """

    tm = timeline.timemap
    fps = timeline.fps
    layout = timeline.layout
    v = layout.video
    box_w, box_h = (CANVAS_W, CANVAS_H) if layout.mode == "fill" else (v.w, v.h)
    chains = [f"[{src}]fps={fps},trim=end_frame={tm.source_frames},setpts=N/({fps}*TB),{place_filter(layout)}[src]"]
    label = "src"
    if tm.hold_at is not None:
        chains.append(
            f"[src]split=2[pre][post];"
            f"[pre]trim=end_frame={tm.hold_at},tpad=stop_mode=clone:stop={tm.hold_frames}[held];"
            f"[post]trim=start_frame={tm.hold_at},setpts=PTS-STARTPTS[rest];"
            f"[held][rest]concat=n=2:v=1:a=0,setpts=N/({fps}*TB)[timed]"
        )
        label = "timed"
    if timeline.punch_at is not None:
        p = timeline.punch_at
        zoom = f"1+0.075*({_ease('on', 0, 5)}-{_ease('on', 12, 10)})"
        chains.append(
            f"[{label}]split=3[z0][z1][z2];"
            f"[z0]trim=end_frame={p}[za];"
            f"[z1]trim=start_frame={p}:end_frame={p + PUNCH_FRAMES},setpts=PTS-STARTPTS,"
            f"zoompan=z='{zoom}':x='iw/2-iw/zoom/2':y='ih/2-ih/zoom/2':d=1:s={box_w}x{box_h}:fps={fps}[zb];"
            f"[z2]trim=start_frame={p + PUNCH_FRAMES},setpts=PTS-STARTPTS[zc];"
            f"[za][zb][zc]concat=n=3:v=1:a=0,setpts=N/({fps}*TB)[punched]"
        )
        label = "punched"
    x, y = video_offset(layout)
    chains.append(f"color=c={SHELL}:s={CANVAS_W}x{CANVAS_H}:r={fps},trim=end_frame={timeline.total_frames}[canvas]")
    chains.append(f"[canvas][{label}]overlay={x}:{y}:eof_action=repeat,format=yuv420p[base]")
    return chains


def progress_source(timeline: Timeline) -> str:
    """The continuous progress fill (x60 y174 870x12, round caps), drawn per frame by geq."""

    r, g, b = ACCENTS[timeline.style]
    fill = f"(870*(N+1)/{timeline.total_frames})"
    left = "clip(6.5-hypot(max(6-X-0.5,0),Y+0.5-6),0,1)"
    right = f"clip(6.5-hypot(max(X+0.5-({fill}-6),0),Y+0.5-6),0,1)"
    return (
        f"color=c=black:s=870x12:r={timeline.fps},trim=end_frame={timeline.total_frames},format=rgba,"
        f"geq=r={r}:g={g}:b={b}:a='255*min({left},{right})'[prog]"
    )


def audio_graph(timeline: Timeline, media: MediaInfo, gain_db: float, cue_input: str | None, silence_input: str | None) -> list[str]:
    tm = timeline.timemap
    total_samples = timeline.total_frames * tm.samples_per_frame
    chains = []
    if media.has_audio:
        speech = f"[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,volume={gain_db:.2f}dB"
        split = tm.audio_split_sample
        if split is not None:
            fade_at = max(0.0, split / 48000 - 0.003)
            chains.append(
                f"{speech},asplit=2[s0][s1];"
                f"[s0]atrim=end_sample={split},afade=t=out:st={fade_at:.6f}:d=0.003[sa];"
                f"[s1]atrim=start_sample={split},asetpts=PTS-STARTPTS,afade=t=in:d=0.003[sb];"
                f"anullsrc=r=48000:cl=stereo,atrim=end_sample={tm.audio_inserted_samples}[gap];"
                f"[sa][gap][sb]concat=n=3:v=0:a=1,apad=whole_len={total_samples}[speech]"
            )
        else:
            chains.append(f"{speech},apad=whole_len={total_samples}[speech]")
    else:
        chains.append(f"[{silence_input}]atrim=end_sample={total_samples}[speech]")
    if cue_input is not None:
        chains.append(f"[{cue_input}]aresample=48000,pan=stereo|c0=c0|c1=c0[cues]")
        chains.append("[speech][cues]amix=inputs=2:normalize=0:duration=first[mixed]")
        last = "mixed"
    else:
        last = "speech"
    chains.append(f"[{last}]alimiter=limit={LIMIT}:level=0:attack=2:release=60,atrim=end_sample={total_samples}[a]")
    return chains


def link_sequence(captured: list[int], frame_count: int, frames_dir: Path, seq_dir: Path) -> str:
    """One file per output frame: captured frames as themselves, the rest as links to
    the last capture. Returns the image2 pattern for ffmpeg (exact 30 fps timing)."""

    seq_dir.mkdir(parents=True, exist_ok=True)
    wanted = set(captured)
    last = captured[0]
    for index in range(frame_count):
        if index in wanted:
            last = index
        link = seq_dir / f"s{index:06d}.png"
        if link.is_symlink() or link.exists():
            link.unlink()
        link.symlink_to((frames_dir / frame_name(last)).resolve())
    return str(seq_dir / "s%06d.png")


def ffmpeg_command(
    video: Path,
    sequence: str,
    out: Path,
    timeline: Timeline,
    media: MediaInfo,
    *,
    gain_db: float = 0.0,
    cues_wav: Path | None = None,
    crf: int = 20,
    preset: str = "medium",
) -> list[str]:
    ffmpeg = require("ffmpeg")
    fps = timeline.fps
    total_s = timeline.total_frames / fps
    command = [ffmpeg, "-y", "-v", "error", "-stats", "-t", f"{timeline.duration_ms / 1000:.3f}", "-i", str(video)]
    # Chrome writes fully opaque captures without an alpha channel (the scene keeps one
    # pixel transparent to avoid that). A pixel format change would otherwise rebuild the
    # whole graph mid-stream, restarting the audio chain; with -reinit_filter 0 it fails.
    command += ["-reinit_filter", "0", "-framerate", str(fps), "-start_number", "0", "-i", sequence]
    index = 2
    cue_input = silence_input = None
    if cues_wav is not None:
        command += ["-i", str(cues_wav)]
        cue_input = f"{index}:a"
        index += 1
    if not media.has_audio:
        command += ["-f", "lavfi", "-t", f"{total_s:.3f}", "-i", "anullsrc=r=48000:cl=stereo"]
        silence_input = f"{index}:a"
    filters = video_graph(timeline)
    filters.append("[1:v]format=rgba[ov]")
    filters.append(progress_source(timeline))
    filters.append("[base][ov]overlay=0:0:eof_action=repeat:format=auto[comp]")
    filters.append("[comp][prog]overlay=60:174:format=auto,format=yuv420p[v]")
    filters += audio_graph(timeline, media, gain_db, cue_input, silence_input)
    command += ["-filter_complex", ";".join(filters), "-map", "[v]", "-map", "[a]"]
    command += [
        "-frames:v", str(timeline.total_frames),
        "-r", str(fps),
        "-c:v", "libx264", "-preset", preset, "-crf", str(crf), "-pix_fmt", "yuv420p",
        "-profile:v", "high", "-c:a", "aac", "-b:a", "160k", "-ar", "48000",
        "-movflags", "+faststart",
        str(out),
    ]
    return command


def cover_command(video: Path, overlay_png: Path, out: Path, timeline: Timeline) -> list[str]:
    fps = timeline.fps
    frame = timeline.cover_source_frame
    layout = timeline.layout
    chain = (
        f"[0:v]fps={fps},trim=start_frame={frame}:end_frame={frame + 1},setpts=PTS-STARTPTS,"
        f"{place_filter(layout)}[src];"
        f"color=c={SHELL}:s={CANVAS_W}x{CANVAS_H}:r={fps},trim=end_frame=1[canvas];"
        f"[canvas][src]overlay={video_offset(layout)[0]}:{video_offset(layout)[1]}:eof_action=repeat,format=rgba[b];"
        "[b][1:v]overlay=0:0:format=auto,format=rgb24[v]"
    )
    return [
        require("ffmpeg"), "-y", "-v", "error", "-i", str(video), "-i", str(overlay_png),
        "-filter_complex", chain, "-map", "[v]", "-frames:v", "1", "-update", "1", str(out),
    ]


def measure_loudness(video: Path, media: MediaInfo, duration_ms: int) -> tuple[float, float]:
    """(integrated LUFS, true peak dBTP) of the source speech, as ffmpeg's loudnorm measures it."""

    if not media.has_audio:
        return float("-inf"), float("-inf")
    result = subprocess.run(
        [
            require("ffmpeg"), "-hide_banner", "-nostats", "-t", f"{duration_ms / 1000:.3f}", "-i", str(video), "-vn",
            "-af", "aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,loudnorm=print_format=json",
            "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
    )
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", result.stderr)
    if result.returncode != 0 or not match:
        raise MediaError(f"could not measure loudness: {result.stderr.strip()[-300:]}")
    data = json.loads(match.group(0))

    def number(key: str) -> float:
        try:
            return float(data[key])
        except (KeyError, ValueError):
            return float("-inf")

    return number("input_i"), number("input_tp")


def speech_gain(integrated: float) -> float:
    """Linear gain (dB) that brings active speech to about -16 LUFS; none for silence."""

    if integrated == float("-inf") or integrated < -60:
        return 0.0
    return max(-20.0, min(20.0, TARGET_LUFS - integrated))


def frame_name(index: int) -> str:
    return f"f{index:06d}.png"


def default_workers() -> int:
    return max(1, min(6, (os.cpu_count() or 2) // 2))


def _chunks(items: list[int], count: int) -> list[list[int]]:
    size = -(-len(items) // count)
    return [items[i:i + size] for i in range(0, len(items), size)]


def capture_frames(
    timeline: Timeline,
    frames_dir: Path,
    *,
    workers: int = 1,
    cover_png: Path | None = None,
    log: Callable[[str], None] = print,
) -> tuple[list[int], list[str]]:
    scene = json.dumps(timeline.to_scene(), ensure_ascii=False)
    with Chrome(CANVAS_W, CANVAS_H) as chrome:
        chrome.open(scene_path())
        info = chrome.evaluate(f"window.__scene.init({scene})") or {}
        captured = list(chrome.evaluate("window.__scene.changes()"))
        if cover_png is not None:
            chrome.evaluate(f"window.__scene.init({json.dumps(timeline.to_scene(cover=True), ensure_ascii=False)})")
            chrome.evaluate("window.__scene.cover()")
            chrome.screenshot(cover_png)
    log(f"  {len(captured)} of {timeline.total_frames} frames change; capturing with {workers} browser(s)")
    done = [0]

    def work(chunk: list[int]) -> None:
        with Chrome(CANVAS_W, CANVAS_H) as browser:
            browser.open(scene_path())
            browser.evaluate(f"window.__scene.init({scene})")
            for index in chunk:
                browser.evaluate(f"window.__scene.render({index})")
                browser.screenshot(frames_dir / frame_name(index))
                done[0] += 1

    chunks = _chunks(captured, max(1, min(workers, len(captured))))
    with ThreadPoolExecutor(max_workers=len(chunks)) as pool:
        for future in [pool.submit(work, chunk) for chunk in chunks]:
            future.result()
    return captured, list(info.get("warnings") or [])


def render(
    video: Path,
    cards_path: Path,
    out: Path,
    *,
    draft: bool = False,
    keep_frames: Path | None = None,
    crf: int = 20,
    preset: str = "medium",
    style: str = DEFAULT_STYLE,
    sfx: bool = True,
    cover: bool = True,
    low_motion: bool = False,
    workers: int | None = None,
    log: Callable[[str], None] = print,
) -> RenderStats:
    if style not in STYLES:
        raise ValueError(f"style must be one of {', '.join(STYLES)}")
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
    timeline = build_timeline(cards, draft=draft or bool(cards.unreviewed()), style=style, low_motion=low_motion)
    out.parent.mkdir(parents=True, exist_ok=True)
    workers = workers or default_workers()
    tm = timeline.timemap
    if tm.hold_at is not None:
        log(f"hold: {tm.hold_frames} frames at output frame {tm.hold_at} ({tm.hold_at / timeline.fps:.2f}s)")
    else:
        log("hold: none (no clean pause at the lead verdict, or disabled)")

    with tempfile.TemporaryDirectory(prefix="factclip-frames-") as tmp:
        frames_dir = keep_frames or Path(tmp)
        frames_dir.mkdir(parents=True, exist_ok=True)
        cover_overlay = Path(tmp) / "cover-overlay.png" if cover else None
        log(f"capturing overlay frames ({timeline.layout.mode} layout, style {style})")
        started = time.monotonic()
        captured, warnings = capture_frames(timeline, frames_dir, workers=workers, cover_png=cover_overlay, log=log)
        capture_s = time.monotonic() - started
        for warning in warnings:
            log(f"warning: {warning}")
        sequence = link_sequence(captured, timeline.total_frames, frames_dir, Path(tmp) / "sequence")
        log(f"captured {len(captured)} of {timeline.total_frames} frames in {capture_s:.1f}s; encoding")
        started = time.monotonic()
        integrated, peak = measure_loudness(video, media, timeline.duration_ms)
        gain = speech_gain(integrated)
        cues_wav = None
        if sfx and timeline.cues:
            reference = peak + gain if peak != float("-inf") else -6.0
            cues_wav = write_wav(cue_track(timeline.cues, timeline.total_frames, timeline.fps, reference), Path(tmp) / "cues.wav")
        command = ffmpeg_command(video, sequence, out, timeline, media, gain_db=gain, cues_wav=cues_wav, crf=crf, preset=preset)
        result = subprocess.run(command, capture_output=True, text=True)
        if result.returncode != 0:
            raise MediaError(f"ffmpeg failed: {result.stderr.strip()[-800:]}")
        cover_path = None
        if cover_overlay is not None:
            cover_path = out.with_suffix(".cover.png")
            result = subprocess.run(cover_command(video, cover_overlay, cover_path, timeline), capture_output=True, text=True)
            if result.returncode != 0:
                raise MediaError(f"ffmpeg could not write the cover: {result.stderr.strip()[-400:]}")
        encode_s = time.monotonic() - started
    return RenderStats(timeline.total_frames, len(captured), capture_s, encode_s, out, cover_path, workers, tuple(warnings))
