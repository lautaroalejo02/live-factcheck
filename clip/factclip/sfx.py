"""Original sound cues, synthesized at render time. No samples, no music, nothing copyrighted.

Recipes follow the audio table of `design/TIKTOK-MOTION.md`: 48 kHz mono
oscillators and fixed-seed noise. Each cue is generated at a peak of 1.0, then
placed on a track the length of the output at `frame * 1600` samples with a
gain relative to the measured speech peak. ffmpeg mixes that track under the
speech without normalization and limits the result.
"""

from __future__ import annotations

import array
import math
import random
import wave
from collections.abc import Sequence
from pathlib import Path

from factclip.timeline import Cue

RATE = 48000


def _biquad(samples: list[float], kind: str, freq: float, q: float = 0.7071) -> list[float]:
    """RBJ cookbook second-order filter (`lowpass`, `highpass`, `bandpass`)."""

    w0 = 2 * math.pi * freq / RATE
    alpha = math.sin(w0) / (2 * q)
    cos = math.cos(w0)
    if kind == "lowpass":
        b = [(1 - cos) / 2, 1 - cos, (1 - cos) / 2]
    elif kind == "highpass":
        b = [(1 + cos) / 2, -(1 + cos), (1 + cos) / 2]
    elif kind == "bandpass":
        b = [alpha, 0.0, -alpha]
    else:
        raise ValueError(kind)
    a0, a1, a2 = 1 + alpha, -2 * cos, 1 - alpha
    b0, b1, b2 = (x / a0 for x in b)
    a1, a2 = a1 / a0, a2 / a0
    out: list[float] = []
    x1 = x2 = y1 = y2 = 0.0
    for x in samples:
        y = b0 * x + b1 * x1 + b2 * x2 - a1 * y1 - a2 * y2
        out.append(y)
        x2, x1, y2, y1 = x1, x, y1, y
    return out


def _noise(n: int, seed: int) -> list[float]:
    rng = random.Random(seed)
    return [rng.uniform(-1.0, 1.0) for _ in range(n)]


def _normalize(samples: list[float]) -> list[float]:
    peak = max((abs(x) for x in samples), default=0.0)
    return [x / peak for x in samples] if peak > 0 else samples


def whoosh() -> list[float]:
    """100 ms seeded white noise, 650 Hz high-pass, 3 kHz low-pass; 65 ms rise, 35 ms fall."""

    n = int(0.100 * RATE)
    rise = int(0.065 * RATE)
    body = _biquad(_biquad(_noise(n, 11), "highpass", 650), "lowpass", 3000)
    env = [(i / rise) if i < rise else max(0.0, (n - i) / (n - rise)) for i in range(n)]
    return _normalize([s * e * e for s, e in zip(body, env)])


def impact() -> list[float]:
    """115 ms sine glide 165 -> 82 Hz, 3 ms attack, exponential decay; 12 ms of 1.8 kHz noise 9 dB down."""

    n = int(0.115 * RATE)
    attack = int(0.003 * RATE)
    duration = n / RATE
    ratio = 82 / 165
    k = math.log(ratio) / duration
    out = []
    for i in range(n):
        t = i / RATE
        phase = 2 * math.pi * 165 * (math.exp(k * t) - 1) / k
        env = (i / attack) if i < attack else math.exp(-(t - attack / RATE) / 0.032)
        out.append(math.sin(phase) * env)
    out = _normalize(out)
    m = int(0.012 * RATE)
    click = _normalize(_biquad(_noise(m, 23), "bandpass", 1800, q=2.0))
    gain = 10 ** (-9 / 20)
    for i in range(m):
        out[i] += click[i] * gain * (1 - i / m)
    return _normalize(out)


def tick(freq: float) -> list[float]:
    """36 ms sine, 2 ms attack and 34 ms fade."""

    n = int(0.036 * RATE)
    attack = int(0.002 * RATE)
    return _normalize([math.sin(2 * math.pi * freq * i / RATE) * ((i / attack) if i < attack else (n - i) / (n - attack)) for i in range(n)])


def chime() -> list[float]:
    """140 ms 520 Hz sine with a 780 Hz partial 9 dB down; 5 ms attack, soft tail."""

    n = int(0.140 * RATE)
    attack = int(0.005 * RATE)
    partial = 10 ** (-9 / 20)
    out = []
    for i in range(n):
        t = i / RATE
        env = (i / attack) if i < attack else math.cos(0.5 * math.pi * (i - attack) / (n - attack)) ** 2
        out.append((math.sin(2 * math.pi * 520 * t) + partial * math.sin(2 * math.pi * 780 * t)) * env)
    return _normalize(out)


def cue_sound(kind: str) -> list[float]:
    if kind == "whoosh":
        return whoosh()
    if kind == "impact":
        return impact()
    if kind == "tick_low":
        return tick(950)
    if kind == "tick_high":
        return tick(1180)
    if kind == "chime":
        return chime()
    raise ValueError(f"unknown cue {kind}")


def cue_track(cues: Sequence[Cue], total_frames: int, fps: int, reference_peak_db: float) -> list[float]:
    """A mono track of the output's length with every cue at its level (linear floats)."""

    per_frame = RATE // fps
    track = [0.0] * (total_frames * per_frame)
    sounds: dict[str, list[float]] = {}
    for cue in cues:
        sound = sounds.setdefault(cue.kind, cue_sound(cue.kind))
        gain = 10 ** ((reference_peak_db + cue.level_db) / 20)
        start = cue.frame * per_frame
        for i, sample in enumerate(sound):
            if start + i >= len(track):
                break
            track[start + i] += sample * gain
    return track


def write_wav(samples: Sequence[float], path: Path) -> Path:
    data = array.array("h", (max(-32767, min(32767, round(s * 32767))) for s in samples))
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(data.tobytes())
    return path
