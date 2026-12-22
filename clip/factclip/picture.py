"""Checks on the source picture that a reviewer should know about (amendments A8 and A9).

- **Softness**: a 1280x720 shot filled to 1080x1920 enlarges every source pixel about
  2.7 times (more with the punch-ins). Review says so and recommends a 1080p source.
- **Third-party marks**: a broadcaster logo or watermark in a corner. Platforms demote
  reposted footage. This is a heuristic, not a detector: it samples frames across the
  clip and looks, in each corner, for high-contrast detail that does not change while
  the rest of the picture does. A static background (a wall, a lectern) can trigger it
  and a semi-transparent or animated logo can escape it. Review says whether the corner
  is inside the vertical crop; `framing.focus_x` and `framing.zoom` move it out.
"""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path

from factclip.cards import CardsFile, Framing
from factclip.media import require
from factclip.timeline import PUNCH_SECOND, placement_for

SOFT_UPSCALE = 2.0  # a 16:9 1080p shot fills at 1.78x (1.92x with the punch-ins), the best it can do; 720p is 2.67x
SAMPLE_W, SAMPLE_H = 160, 90
SAMPLES = 12
CORNER_W, CORNER_H = 0.24, 0.20  # fractions of the frame
STATIC_STD = 6.0  # grey levels: a pixel that changes less than this across the samples is static
EDGE = 28.0  # grey-level gradient that counts as detail
MIN_DENSITY = 0.05  # share of the corner that must be static detail
RATIO = 2.0  # and this many times the frame's own share


def upscale_factor(width: int, height: int, framing: Framing | None = None) -> float:
    framing = framing or Framing()
    placement = placement_for(width, height, framing)
    return placement.scale * (PUNCH_SECOND if framing.punch_in else 1.0)


def softness_note(cards: CardsFile) -> str | None:
    w, h = cards.video.width, cards.video.height
    factor = upscale_factor(w, h, cards.framing)
    if factor <= SOFT_UPSCALE:
        return None
    return (f"the source is {w}x{h}: filling 1080x1920 enlarges it {factor:.1f}x"
            + (" with the punch-ins" if cards.framing.punch_in else "")
            + ", so faces will look soft. Use a 1080p (or vertical) source if one exists"
            + (", or turn off framing.punch_in" if cards.framing.punch_in else ""))


@dataclass(frozen=True)
class CornerMark:
    corner: str  # top-left | top-right | bottom-left | bottom-right
    density: float  # share of the corner that is static detail
    ratio: float  # against the whole frame
    visible: bool  # inside the vertical crop
    box: tuple[int, int, int, int]  # source pixels x0, y0, x1, y1


def sample_frames(video: Path, duration_ms: int, samples: int = SAMPLES) -> list[list[int]]:
    """`samples` grey frames of SAMPLE_W x SAMPLE_H, evenly spread over the clip."""

    rate = samples / max(1.0, duration_ms / 1000)
    result = subprocess.run(
        [require("ffmpeg"), "-v", "error", "-i", str(video), "-vf",
         f"fps={rate:.5f},scale={SAMPLE_W}:{SAMPLE_H}:flags=area,format=gray", "-frames:v", str(samples),
         "-f", "rawvideo", "-"],
        capture_output=True,
    )
    data = result.stdout
    size = SAMPLE_W * SAMPLE_H
    return [list(data[i:i + size]) for i in range(0, len(data) - size + 1, size)]


def static_detail(frames: list[list[int]]) -> list[bool]:
    """Per pixel: detail (an edge in the average picture) that stays put across the samples."""

    n = len(frames)
    size = SAMPLE_W * SAMPLE_H
    mean = [sum(frame[i] for frame in frames) / n for i in range(size)]
    std = [(sum((frame[i] - mean[i]) ** 2 for frame in frames) / n) ** 0.5 for i in range(size)]
    out = [False] * size
    for y in range(1, SAMPLE_H - 1):
        for x in range(1, SAMPLE_W - 1):
            i = y * SAMPLE_W + x
            gx = mean[i + 1] - mean[i - 1]
            gy = mean[i + SAMPLE_W] - mean[i - SAMPLE_W]
            out[i] = std[i] < STATIC_STD and (gx * gx + gy * gy) ** 0.5 > EDGE
    return out


def corner_marks_from(mask: list[bool], width: int, height: int, framing: Framing | None = None) -> list[CornerMark]:
    total = sum(mask) / len(mask)
    cw, ch = int(SAMPLE_W * CORNER_W), int(SAMPLE_H * CORNER_H)
    corners = {
        "top-left": (0, 0), "top-right": (SAMPLE_W - cw, 0),
        "bottom-left": (0, SAMPLE_H - ch), "bottom-right": (SAMPLE_W - cw, SAMPLE_H - ch),
    }
    placement = placement_for(width, height, framing or Framing())
    vx0, vy0, vx1, vy1 = placement.visible_source(width, height)
    marks = []
    for name, (x0, y0) in corners.items():
        cells = [mask[y * SAMPLE_W + x] for y in range(y0, y0 + ch) for x in range(x0, x0 + cw)]
        density = sum(cells) / len(cells)
        ratio = density / (total + 0.01)
        if density < MIN_DENSITY or ratio < RATIO:
            continue
        sx0, sy0 = round(x0 / SAMPLE_W * width), round(y0 / SAMPLE_H * height)
        sx1, sy1 = round((x0 + cw) / SAMPLE_W * width), round((y0 + ch) / SAMPLE_H * height)
        overlap = max(0.0, min(sx1, vx1) - max(sx0, vx0)) * max(0.0, min(sy1, vy1) - max(sy0, vy0))
        visible = overlap > 0.15 * (sx1 - sx0) * (sy1 - sy0)
        marks.append(CornerMark(name, round(density, 3), round(ratio, 1), visible, (sx0, sy0, sx1, sy1)))
    return marks


def corner_marks(video: Path, cards: CardsFile) -> list[CornerMark]:
    frames = sample_frames(video, cards.video.duration_ms)
    if len(frames) < 3:
        return []
    return corner_marks_from(static_detail(frames), cards.video.width, cards.video.height, cards.framing)


def mark_notes(marks: list[CornerMark]) -> list[str]:
    notes = []
    for mark in marks:
        where = ("INSIDE the vertical crop: platforms may demote reposted footage; move framing.focus_x or raise "
                 "framing.zoom until the corner is out (review --preview shows the crop)") if mark.visible else (
                 "outside the vertical crop, so it does not show")
        notes.append(f"possible logo or watermark in the {mark.corner} corner (source x {mark.box[0]}-{mark.box[2]}, "
                     f"y {mark.box[1]}-{mark.box[3]}; heuristic: static detail {mark.density:.0%} of the corner, "
                     f"{mark.ratio:.1f}x the frame): {where}")
    return notes


def picture_notes(cards: CardsFile, video: Path | None) -> list[str]:
    notes = []
    soft = softness_note(cards)
    if soft:
        notes.append(soft)
    if video is not None and video.is_file():
        try:
            notes.extend(mark_notes(corner_marks(video, cards)))
        except Exception as exc:  # a heuristic must not stop review or render
            notes.append(f"corner logo check skipped ({type(exc).__name__})")
    return notes
