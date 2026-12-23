"""Stage 3: video + `cards.json` -> vertical 1080x1920 mp4 (+ cover PNG). Never calls an API.

How a video is made ("Al dato", design/TIKTOK-V2.md):
1. `timeline.build_timeline` decides the placement of the source, every beat, the
   inserted stills, the caption pages and the sound cues, in integer output frames.
2. Headless Chrome loads the canvas scene. `__scene.changes()` lists the frames
   whose draw list differs from the frame before; only those are captured, by
   several Chrome processes in parallel. Every other frame repeats a capture.
3. ffmpeg normalizes the source to 30 fps, places it (crop and fill around the
   reviewer's eye point, or a sharp copy over a blurred fill), cuts it into the
   time map's segments (played runs and stills), lays the overlay PNGs over it,
   and builds the audio from the same segments (silence under each still, 3 ms
   fades at each cut) with the synthesized cues mixed under the speech.
4. The cover is the lead finding's neutral still with the scene's cover composition.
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
from factclip.media import MediaError, MediaInfo, probe, probe_audio, require
from factclip.sfx import cue_track, write_wav
from factclip.timeline import CANVAS_H, CANVAS_W, DEFAULT_STYLE, STYLES, Placement, Timeline, build_timeline

MUTE_FADE_S = 0.12  # the source sound fades out over this at the out point
VOICE_LEAD_FRAMES = 10  # the voice starts after the fact's tick (D + 5, 112 ms)
VOICE_TAIL_FRAMES = 6  # and ends this far before the last frame
DUCK_DB = -14.0  # the source sound under the voice

TARGET_LUFS = -16.0
LIMIT = 0.84  # about -1.5 dBFS sample peak, which keeps true peak under -1 dBTP
FADE_S = 0.003
DIM = 0.65  # the blurred fill is dimmed 35 % toward black


class RenderRefused(RuntimeError):
    pass


class NothingToRender(RenderRefused):
    """No card is included: there is no finding to show, so no video (draft or final) is made."""


NOTHING_TO_RENDER = (
    "no card to show: cards.json has no included card, so there is nothing to put in a video and none was written. "
    "Set \"include\": true on a card you want, or check another moment."
)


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
    if not cards.included():
        raise NothingToRender(NOTHING_TO_RENDER)
    if draft:
        return
    pending = cards.unreviewed()
    if pending:
        ids = ", ".join(card.id for card in pending)
        raise RenderRefused(
            f"cards not reviewed: {ids}. Read them (factclip review), fix or drop what is wrong, "
            "set \"reviewed\": true, or render a watermarked draft with --draft."
        )
    unconfirmed = [card for card in cards.included() if card.before_after is not None and card.before_after.needs_confirmation]
    if unconfirmed:
        ids = ", ".join(card.id for card in unconfirmed)
        raise RenderRefused(
            f"before/after needs confirmation: {ids}. The evidence dates a value differently in different snippets "
            "(see before_after.alternatives): open the primary document, fix the periods if needed and set "
            "\"needs_confirmation\": false, or render a draft with --draft."
        )
    unsourced = cards.unsourced()
    if unsourced:
        ids = ", ".join(card.id for card in unsourced)
        raise RenderRefused(
            f"cards without a source: {ids}. A public verdict names its source: add one to `sources`, "
            "drop the card (include: false), or render a draft with --draft (it shows \"Falta la fuente\")."
        )


def place_filter(placement: Placement, src: str = "src", out: str = "placed") -> str:
    """Filter chain(s) from `[src]` to `[out]`: the source placed on the 1080x1920 canvas."""

    p = placement
    sharp = f"scale={p.w}:{p.h}:flags=lanczos,setsar=1"
    if not p.blur:
        return f"[{src}]{sharp},crop={CANVAS_W}:{CANVAS_H}:{-p.x}:{-p.y}[{out}]"
    # Blurred cover copy: computed at quarter size (sigma 11 there is sigma 44 at output).
    cover = max(CANVAS_W / (p.w / p.scale), CANVAS_H / (p.h / p.scale))
    cw, ch = max(270, round(p.w / p.scale * cover / 4)), max(480, round(p.h / p.scale * cover / 4))
    return (
        f"[{src}]split=2[bgsrc][fgsrc];"
        f"[bgsrc]scale={cw}:{ch},crop=270:480:(iw-270)/2:(ih-480)/2,gblur=sigma=11,"
        f"scale={CANVAS_W}:{CANVAS_H}:flags=bicubic,colorchannelmixer=rr={DIM}:gg={DIM}:bb={DIM},setsar=1[bg];"
        f"[fgsrc]{sharp}[fg];[bg][fg]overlay={p.x}:{p.y}[{out}]"
    )


def video_graph(timeline: Timeline, src: str = "0:v") -> list[str]:
    """Filter chains from the source video to `[base]` (1080x1920, output clock, stills included).

    The placed source is split into the time map's segments: played runs are
    trimmed, stills are one frame cloned. A solid canvas exactly `total_frames`
    long carries the concatenation, so the output length never depends on the source.
    """

    tm = timeline.timemap
    fps = timeline.fps
    start, stop = timeline.offset, timeline.offset + tm.source_frames
    chains = [f"[{src}]fps={fps},trim=start_frame={start}:end_frame={stop},setpts=N/({fps}*TB)[src]"]
    chains.append(place_filter(timeline.placement))
    segments = tm.segments()
    if len(segments) == 1:
        label = "placed"
    else:
        names = [f"g{i}" for i in range(len(segments))]
        parts = [f"[placed]split={len(segments)}" + "".join(f"[{n}in]" for n in names)]
        for name, seg in zip(names, segments):
            if seg.kind == "play":
                parts.append(f"[{name}in]trim=start_frame={seg.source}:end_frame={seg.source + seg.frames},setpts=PTS-STARTPTS[{name}]")
            else:
                parts.append(
                    f"[{name}in]trim=start_frame={seg.source}:end_frame={seg.source + 1},setpts=PTS-STARTPTS,"
                    f"tpad=stop_mode=clone:stop={seg.frames - 1}[{name}]"
                )
        parts.append("".join(f"[{n}]" for n in names) + f"concat=n={len(names)}:v=1:a=0,setpts=N/({fps}*TB)[timed]")
        chains.append(";".join(parts))
        label = "timed"
    chains.append(f"color=c=black:s={CANVAS_W}x{CANVAS_H}:r={fps},trim=end_frame={timeline.total_frames}[canvas]")
    zoom = zoom_filter(timeline)
    if zoom:
        chains.append(f"[canvas][{label}]overlay=0:0:eof_action=repeat,{zoom},format=yuv420p[base]")
    else:
        chains.append(f"[canvas][{label}]overlay=0:0:eof_action=repeat,format=yuv420p[base]")
    return chains


def zoom_expression(keys: list[tuple[int, float]], var: str = "on") -> str:
    """Piecewise-linear zoom over the output frame number, as an ffmpeg expression."""

    if len(keys) == 1:
        return f"{keys[0][1]:.5f}"
    expr = f"{keys[-1][1]:.5f}"
    for (f0, z0), (f1, z1) in reversed(list(zip(keys, keys[1:]))):
        slope = (z1 - z0) / (f1 - f0)
        expr = f"if(lt({var},{f1}),{z0:.5f}+{slope:.8f}*({var}-{f0}),{expr})"
    return expr


def zoom_filter(timeline: Timeline) -> str:
    """The slow punch-ins (A8) toward the eye point, deterministic in the output frame number.

    `perspective` maps a sub-pixel source rectangle onto the canvas with cubic interpolation,
    so a push of 0.2 px per frame moves evenly. (zoompan rounds its crop to whole pixels: at
    this speed the picture stepped every few frames, which reads as jitter.)"""

    keys = timeline.zoom
    if len(keys) <= 1 and abs(keys[0][1] - 1.0) < 1e-9:
        return ""
    ex = min(max(timeline.placement.eye[0], 0), CANVAS_W)
    ey = min(max(timeline.placement.eye[1], 0), CANVAS_H)
    z = f"({zoom_expression(keys)})"
    left, right = f"{ex:.1f}-{ex:.1f}/{z}", f"{ex:.1f}+(W-{ex:.1f})/{z}"
    top, bottom = f"{ey:.1f}-{ey:.1f}/{z}", f"{ey:.1f}+(H-{ey:.1f})/{z}"
    return (
        f"perspective=x0='{left}':y0='{top}':x1='{right}':y1='{top}':x2='{left}':y2='{bottom}':"
        f"x3='{right}':y3='{bottom}':interpolation=cubic:eval=frame"
    )


@dataclass(frozen=True)
class VoicePlan:
    """Where a recorded narration goes (A10): after the lead finding's fact appears, over the
    fact and context beats, with the source sound ducked there."""

    start: int  # output frame
    end: int  # output frame (exclusive)
    truncated: bool  # the recording is longer than the room; it fades out at `end`
    gain_db: float = 0.0


def voice_plan(timeline: Timeline, voice_ms: int, gain_db: float = 0.0) -> VoicePlan | None:
    first = next((beat for beat in timeline.beats if not beat.final), None)
    if first is None or voice_ms <= 0:
        return None
    start = first.d + VOICE_LEAD_FRAMES
    room = max(0, timeline.total_frames - VOICE_TAIL_FRAMES - start)
    frames = -(-voice_ms * timeline.fps // 1000)
    return VoicePlan(start, start + min(frames, room), frames > room, gain_db)


def audio_graph(
    timeline: Timeline,
    media: MediaInfo,
    gain_db: float,
    cue_input: str | None,
    silence_input: str | None,
    voice_input: str | None = None,
    voice: VoicePlan | None = None,
) -> list[str]:
    """Speech on the output clock: each played run keeps its samples, each still is silence.

    The source is cut at the in point and fades out at the out point (`speech_end`), so
    nothing said after the claim is heard. Every run is padded to exactly frames x 1600
    samples, so picture and sound stay in step after any number of stills; a 3 ms fade
    sits on each side of every cut. A voice recording is delayed to its plan and the
    speech is ducked under it."""

    tm = timeline.timemap
    spf = tm.samples_per_frame
    total_samples = timeline.total_frames * spf
    chains = []
    segments = tm.segments()
    mute = ""
    if timeline.speech_end < tm.source_frames:
        at = timeline.speech_end / timeline.fps
        mute = f",afade=t=out:st={max(0.0, at - MUTE_FADE_S):.4f}:d={MUTE_FADE_S}"
    trim = f",atrim=start_sample={timeline.offset * spf},asetpts=PTS-STARTPTS" if timeline.offset else ""
    speech = (f"[0:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo{trim},volume={gain_db:.2f}dB{mute}")
    if media.has_audio and len(segments) > 1:
        plays = [i for i, seg in enumerate(segments) if seg.kind == "play"]
        if len(plays) > 1:
            parts = [f"{speech},asplit={len(plays)}" + "".join(f"[a{i}in]" for i in plays)]
        else:
            parts = [f"{speech}[a{plays[0]}in]"]
        for i, seg in enumerate(segments):
            n = seg.frames * spf
            if seg.kind == "still":
                parts.append(f"anullsrc=r=48000:cl=stereo,atrim=end_sample={n}[a{i}]")
                continue
            chain = f"[a{i}in]atrim=start_sample={seg.source * spf}:end_sample={(seg.source + seg.frames) * spf},asetpts=PTS-STARTPTS,apad=whole_len={n}"
            if i > 0:
                chain += f",afade=t=in:d={FADE_S}"
            if i + 1 < len(segments):
                chain += f",afade=t=out:st={n / 48000 - FADE_S:.6f}:d={FADE_S}"
            parts.append(chain + f"[a{i}]")
        parts.append("".join(f"[a{i}]" for i in range(len(segments))) + f"concat=n={len(segments)}:v=0:a=1,apad=whole_len={total_samples}[speech]")
        chains.append(";".join(parts))
    elif media.has_audio:
        chains.append(f"{speech},atrim=end_sample={tm.source_frames * spf},apad=whole_len={total_samples}[speech]")
    else:
        chains.append(f"[{silence_input}]atrim=end_sample={total_samples}[speech]")
    inputs = ["speech"]
    if voice_input is not None and voice is not None:
        a0, a1 = voice.start / timeline.fps, voice.end / timeline.fps
        chains.append(f"[speech]volume=enable='between(t,{a0:.4f},{a1:.4f})':volume={DUCK_DB}dB[ducked]")
        inputs = ["ducked"]
        delay = round(voice.start * 1000 / timeline.fps)
        length = (voice.end - voice.start) * spf
        fade = f",afade=t=out:st={max(0.0, length / 48000 - 0.25):.4f}:d=0.25" if voice.truncated else ""
        chains.append(
            f"[{voice_input}]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,volume={voice.gain_db:.2f}dB,"
            f"atrim=end_sample={length}{fade},adelay={delay}|{delay},apad=whole_len={total_samples}[voice]"
        )
        inputs.append("voice")
    if cue_input is not None:
        chains.append(f"[{cue_input}]aresample=48000,pan=stereo|c0=c0|c1=c0[cues]")
        inputs.append("cues")
    if len(inputs) > 1:
        chains.append("".join(f"[{name}]" for name in inputs) + f"amix=inputs={len(inputs)}:normalize=0:duration=first[mixed]")
        last = "mixed"
    else:
        last = inputs[0]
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
    voice_file: Path | None = None,
    voice: VoicePlan | None = None,
) -> list[str]:
    ffmpeg = require("ffmpeg")
    fps = timeline.fps
    total_s = timeline.total_frames / fps
    source_s = timeline.offset / fps + timeline.duration_ms / 1000
    command = [ffmpeg, "-y", "-v", "error", "-stats", "-t", f"{source_s:.3f}", "-i", str(video)]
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
        index += 1
    voice_input = None
    if voice_file is not None and voice is not None:
        command += ["-i", str(voice_file)]
        voice_input = f"{index}:a"
        index += 1
    filters = video_graph(timeline)
    filters.append("[1:v]format=rgba[ov]")
    filters.append("[base][ov]overlay=0:0:eof_action=repeat:format=auto,format=yuv420p[v]")
    filters += audio_graph(timeline, media, gain_db, cue_input, silence_input, voice_input, voice)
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
    """The cover frame (near the end of the lead quote, or `editorial.cover_ms`), placed, with
    the cover composition over it: the identity strip, the claim and the verdict."""

    fps = timeline.fps
    frame = timeline.cover_source_frame
    chain = (
        f"[0:v]fps={fps},trim=start_frame={frame}:end_frame={frame + 1},setpts=PTS-STARTPTS[src];"
        + place_filter(timeline.placement)
        + ";[placed]format=rgba[b];[b][1:v]overlay=0:0:format=auto,format=rgb24[v]"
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
    voice: Path | None = None,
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
    p = timeline.placement
    log(f"framing: {p.mode}, source scaled to {p.w}x{p.h} at ({p.x},{p.y}); eye point lands at ({p.eye[0]:.0f},{p.eye[1]:.0f})")
    for beat in timeline.beats:
        kind = "final card" if beat.final else ("delayed finding" if beat.delayed else "finding")
        still = f", {beat.inserted}-frame still of source frame {beat.still}" if beat.inserted else ", no still"
        log(f"{beat.id}: {kind} at output frame {beat.v} ({beat.v / timeline.fps:.2f}s){still}")
    log(f"{tm.source_frames} source frames + {tm.inserted} still frames = {timeline.total_frames} frames")
    pre_warnings = list(timeline.warnings)
    for warning in pre_warnings:
        log(f"warning: {warning}")

    with tempfile.TemporaryDirectory(prefix="factclip-frames-") as tmp:
        frames_dir = keep_frames or Path(tmp)
        frames_dir.mkdir(parents=True, exist_ok=True)
        cover_overlay = Path(tmp) / "cover-overlay.png" if cover else None
        log(f"capturing overlay frames (style {style})")
        started = time.monotonic()
        captured, warnings = capture_frames(timeline, frames_dir, workers=workers, cover_png=cover_overlay, log=log)
        capture_s = time.monotonic() - started
        for warning in warnings:
            log(f"warning: {warning}")
        sequence = link_sequence(captured, timeline.total_frames, frames_dir, Path(tmp) / "sequence")
        log(f"captured {len(captured)} of {timeline.total_frames} frames in {capture_s:.1f}s; encoding")
        started = time.monotonic()
        integrated, _peak = measure_loudness(video, media, media.duration_ms)
        gain = speech_gain(integrated)
        cues_wav = None
        if sfx and timeline.cues:
            cues_wav = write_wav(cue_track(timeline.cues, timeline.total_frames, timeline.fps), Path(tmp) / "cues.wav")
        plan = None
        if voice is not None:
            voice_media = probe_audio(voice)
            if not voice_media.has_audio:
                raise MediaError(f"{voice} has no audio")
            voice_loudness, _ = measure_loudness(voice, voice_media, voice_media.duration_ms)
            plan = voice_plan(timeline, voice_media.duration_ms, speech_gain(voice_loudness))
            if plan is not None:
                log(f"voice: {voice.name} at {plan.start / timeline.fps:.2f}-{plan.end / timeline.fps:.2f} s, "
                    f"source ducked {DUCK_DB:.0f} dB there" + ("; TRUNCATED (record a shorter take)" if plan.truncated else ""))
                if plan.truncated:
                    pre_warnings.append("the voice recording is longer than the fact, context and final card; it fades out early")
        command = ffmpeg_command(video, sequence, out, timeline, media, gain_db=gain, cues_wav=cues_wav, crf=crf, preset=preset,
                                 voice_file=voice if plan is not None else None, voice=plan)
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
    return RenderStats(timeline.total_frames, len(captured), capture_s, encode_s, out, cover_path, workers, tuple(pre_warnings + warnings))
