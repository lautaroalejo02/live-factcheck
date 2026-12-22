"""Source clock <-> output clock, in integer frames. The one place that knows about the hold.

The motion design freezes picture and sound once, at the lead verdict: source frame
`hold_at - 1` stays on screen for `hold_frames` extra frames and the source sound
pauses for the same time, then both resume at source frame `hold_at` with every
original frame and sample in order. Everything that happens at or after `hold_at`
on the source clock happens `hold_frames` later on the output clock.

    output f  < hold_at                      -> source f
    hold_at  <= f < hold_at + hold_frames    -> source hold_at - 1   (the frozen frame)
    output f >= hold_at + hold_frames        -> source f - hold_frames

Events (word starts, card times) are mapped once with `event_frame`, never twice.
Frames sample the clock at their start: frame f shows source time f / fps.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

AUDIO_RATE = 48000


@dataclass(frozen=True)
class TimeMap:
    fps: int
    source_frames: int
    hold_at: int | None = None
    hold_frames: int = 0

    def __post_init__(self) -> None:
        if self.source_frames <= 0:
            raise ValueError("source_frames must be positive")
        if self.hold_at is None:
            if self.hold_frames:
                raise ValueError("hold_frames without hold_at")
        elif not 1 <= self.hold_at < self.source_frames or self.hold_frames <= 0:
            raise ValueError("hold must sit inside the source and last at least one frame")

    @property
    def inserted(self) -> int:
        return self.hold_frames if self.hold_at is not None else 0

    @property
    def output_frames(self) -> int:
        """Frames the source occupies on the output clock (before any end card)."""

        return self.source_frames + self.inserted

    def source_frame(self, output_frame: int) -> int:
        """Which source frame is on screen at `output_frame` (clamped to the last one)."""

        f = output_frame
        if self.hold_at is not None and f >= self.hold_at:
            f = self.hold_at - 1 if f < self.hold_at + self.hold_frames else f - self.hold_frames
        return max(0, min(f, self.source_frames - 1))

    def event_frame(self, source_frame: int) -> int:
        """Output frame of an event that happens at `source_frame`."""

        if self.hold_at is not None and source_frame >= self.hold_at:
            return source_frame + self.hold_frames
        return source_frame

    def frame_of_ms(self, ms: float) -> int:
        """First source frame that shows time `ms` (snaps up)."""

        return math.ceil(ms * self.fps / 1000 - 1e-9)

    def event_ms(self, ms: float) -> int:
        """Output frame of a source-clock event at `ms`."""

        return self.event_frame(self.frame_of_ms(ms))

    def output_ms(self, source_ms: float) -> float:
        """Output time of a source instant (for audio and measurements)."""

        if self.hold_at is not None and source_ms >= self.hold_at * 1000 / self.fps:
            return source_ms + self.hold_frames * 1000 / self.fps
        return source_ms

    # Audio: the hold is a run of silent samples inserted at a frame boundary.
    @property
    def samples_per_frame(self) -> int:
        if AUDIO_RATE % self.fps:
            raise ValueError("fps must divide 48000")
        return AUDIO_RATE // self.fps

    @property
    def audio_split_sample(self) -> int | None:
        return None if self.hold_at is None else self.hold_at * self.samples_per_frame

    @property
    def audio_inserted_samples(self) -> int:
        return self.inserted * self.samples_per_frame
