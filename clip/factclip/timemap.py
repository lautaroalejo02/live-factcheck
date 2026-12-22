"""Source clock <-> output clock, in integer frames. The one place that knows about inserted stills.

The "Al dato" design (`design/TIKTOK-V2.md`) shows each finding in a clean gap
after its claim. When the gap is shorter than the finding needs, a still is
inserted at a source boundary: one source frame stays on screen for a number of
output frames and the source sound pauses for the same time (silent samples).
Then the source resumes at the boundary with every original frame and sample in
order. A finding deferred to a later gap, or past the end of the clip, gets the
neutral still of its own claim rather than whatever is on screen at the boundary.

An insert `(at, still, frames)` goes before source frame `at` (`at == source_frames`
appends it after the last frame). Several inserts may share a boundary; they play
in list order.

    output frames = source frames + every insert's frames
    an event at source frame s happens at output frame s + (frames of inserts with at <= s)

Events (word starts, card times) are mapped once with `event_frame`, never twice.
Frames sample the clock at their start: frame f shows source time f / fps. Audio,
captions, cues and the ffmpeg segment list all come from this one map.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

AUDIO_RATE = 48000


@dataclass(frozen=True)
class Insert:
    at: int  # source boundary: shown before source frame `at`
    still: int  # the source frame on screen
    frames: int


@dataclass(frozen=True)
class Segment:
    kind: str  # "play" | "still"
    source: int  # first source frame played, or the still frame
    frames: int
    out: int  # first output frame


@dataclass(frozen=True)
class TimeMap:
    fps: int
    source_frames: int
    inserts: tuple[Insert, ...] = ()

    def __post_init__(self) -> None:
        if self.source_frames <= 0:
            raise ValueError("source_frames must be positive")
        last = 0
        for insert in self.inserts:
            if not 0 <= insert.at <= self.source_frames:
                raise ValueError(f"insert boundary {insert.at} is outside the source")
            if not 0 <= insert.still < self.source_frames:
                raise ValueError(f"still frame {insert.still} is outside the source")
            if insert.frames <= 0:
                raise ValueError("an insert lasts at least one frame")
            if insert.at < last:
                raise ValueError("inserts must be in boundary order")
            last = insert.at

    @property
    def inserted(self) -> int:
        return sum(insert.frames for insert in self.inserts)

    @property
    def output_frames(self) -> int:
        """Frames of the whole output (the source plus every still)."""

        return self.source_frames + self.inserted

    def segments(self) -> list[Segment]:
        """The output as runs of played source frames and stills, in order."""

        out: list[Segment] = []
        cursor = position = 0
        for insert in self.inserts:
            if insert.at > cursor:
                out.append(Segment("play", cursor, insert.at - cursor, position))
                position += insert.at - cursor
                cursor = insert.at
            out.append(Segment("still", insert.still, insert.frames, position))
            position += insert.frames
        if cursor < self.source_frames:
            out.append(Segment("play", cursor, self.source_frames - cursor, position))
        return out

    def insert_start(self, index: int) -> int:
        """Output frame where insert `index` begins."""

        insert = self.inserts[index]
        return insert.at + sum(other.frames for other in self.inserts[:index])

    def source_frame(self, output_frame: int) -> int:
        """Which source frame is on screen at `output_frame` (clamped to the last one)."""

        for segment in self.segments():
            if output_frame < segment.out + segment.frames:
                if segment.kind == "still":
                    return segment.source
                return max(0, segment.source + output_frame - segment.out)
        return self.source_frames - 1

    def event_frame(self, source_frame: int) -> int:
        """Output frame of an event that happens at `source_frame`."""

        return source_frame + sum(insert.frames for insert in self.inserts if insert.at <= source_frame)

    def frame_of_ms(self, ms: float) -> int:
        """First source frame that shows time `ms` (snaps up)."""

        return math.ceil(ms * self.fps / 1000 - 1e-9)

    def event_ms(self, ms: float) -> int:
        """Output frame of a source-clock event at `ms`."""

        return self.event_frame(self.frame_of_ms(ms))

    def output_ms(self, source_ms: float) -> float:
        """Output time of a source instant (for audio and measurements)."""

        shift = sum(insert.frames for insert in self.inserts if insert.at * 1000 / self.fps <= source_ms)
        return source_ms + shift * 1000 / self.fps

    # Audio: each still is a run of silent samples at a frame boundary.
    @property
    def samples_per_frame(self) -> int:
        if AUDIO_RATE % self.fps:
            raise ValueError("fps must divide 48000")
        return AUDIO_RATE // self.fps
