"""Original sound cues, synthesized at render time. No samples, no music, nothing copyrighted.

Recipes follow the audio table of `design/TIKTOK-V2.md`: mono sine tones at
48 kHz, each swept exponentially over its duration, a 3 ms linear attack from
zero, then an exponential decay to amplitude 0.00001 at the end. Each tone is
made at a peak of 1.0 and placed on a track the length of the output at
`frame * 1600` samples with its peak level (dBFS). ffmpeg pans the track to the
center of the stereo mix, mixes it under the speech without normalization and
limits the result.
"""

from __future__ import annotations

import array
import math
import wave
from collections.abc import Sequence
from pathlib import Path

from factclip.timeline import CUES, Cue

RATE = 48000
ATTACK_S = 0.003
FLOOR = 0.00001


def tone(start_hz: float, end_hz: float, duration_ms: float) -> list[float]:
    """An exponential sine sweep with a 3 ms linear attack and an exponential decay to 1e-5."""

    duration = duration_ms / 1000
    n = int(round(duration * RATE))
    ratio = end_hz / start_hz
    out = []
    for i in range(n):
        t = i / RATE
        if abs(ratio - 1) < 1e-9:
            phase = 2 * math.pi * start_hz * t
        else:
            k = math.log(ratio) / duration
            phase = 2 * math.pi * start_hz * (math.exp(k * t) - 1) / k
        if t < ATTACK_S:
            env = t / ATTACK_S
        else:
            env = math.exp(math.log(FLOOR) * (t - ATTACK_S) / (duration - ATTACK_S))
        out.append(math.sin(phase) * env)
    peak = max(abs(x) for x in out) or 1.0
    return [x / peak for x in out]


def cue_sound(kind: str) -> list[float]:
    if kind not in CUES:
        raise ValueError(f"unknown cue {kind}")
    _, start_hz, end_hz, duration_ms, _ = CUES[kind]
    return tone(start_hz, end_hz, duration_ms)


def cue_track(cues: Sequence[Cue], total_frames: int, fps: int) -> list[float]:
    """A mono track of the output's length with every cue at its peak level (linear floats)."""

    per_frame = RATE // fps
    track = [0.0] * (total_frames * per_frame)
    sounds: dict[str, list[float]] = {}
    for cue in cues:
        sound = sounds.setdefault(cue.kind, cue_sound(cue.kind))
        gain = 10 ** (cue.level_db / 20)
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
