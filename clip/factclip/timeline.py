"""Everything render decides before drawing: layout, card schedule, captions, frames.

Pure functions of `cards.json` and the source video size, so they are unit-tested.
The HTML scene (`scene/scene.html`) only interpolates what this module decides.

Canvas: 1080x1920 (9:16). TikTok, Reels and Shorts draw their own interface over
the right edge (like, comment, share), the bottom (handle, caption, music) and the
top (tabs). Text stays inside `SAFE` so none of it sits under that interface.

Two layouts:
- `stack` (horizontal or square source): the video sits in the upper part, at full
  width, with the live caption under it and the cards below that, on a solid
  background. Its height is capped so a square source leaves room for the cards.
- `fill` (vertical source, aspect up to `FILL_MAX_ASPECT`): the video covers the
  whole frame (cropped at the sides if needed), and caption and cards are drawn
  over it inside the safe area, on solid surfaces.

Card schedule, per included card, in source time (ms):
- `appear`: the quote comes in when it starts being said (`start_ms`), unless the
  previous card still needs reading time; then it waits, but never past the point
  where its own quote ends.
- `verdict_at`: the verdict stamps in after the quote has been said and has been
  on screen at least `MIN_QUOTE_MS`.
- `compact_at`: the card shrinks to a one-line chip (badge and short claim) when the
  next card appears, or `HOLD_MS` after its verdict if nothing follows sooner.
- `exit_at`: the chip leaves when a newer chip pushes it out (`MAX_CHIPS`), or when
  the end card starts.
After the source ends the last frame holds and the end card lists every source.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from urllib.parse import urlsplit

from factclip.cards import VERDICT_LABELS, Card, CardsFile
from factclip.transcript import Turn

CANVAS_W = 1080
CANVAS_H = 1920
FPS = 30


@dataclass(frozen=True)
class Box:
    x: int
    y: int
    w: int
    h: int

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h


# Text never goes outside this box: 60 px from the left, 150 px clear of the right
# action column, 170 px clear of the top tabs, 380 px clear of the bottom caption area.
SAFE = Box(60, 170, CANVAS_W - 60 - 150, CANVAS_H - 170 - 380)

FILL_MAX_ASPECT = 0.85
STACK_MAX_VIDEO_H = 700
STACK_VIDEO_TOP = 110
GAP = 22
CAPTION_H = 136

# Schedule (ms).
MIN_QUOTE_MS = 1200
VERDICT_DELAY_MS = 300
MIN_READ_MS = 2500
HOLD_MS = 7000
MAX_CHIPS = 1
# When the next card forces an early exit, the verdict shows at least this long first.
EARLY_STAMP_MS = 900
END_CARD_BASE_MS = 4500
END_CARD_PER_SOURCE_MS = 500
END_CARD_MAX_MS = 8000

# Animation lengths (ms). The scene uses exactly these; frames inside them are
# captured one by one, frames outside them only when something changes.
ANIM = {
    "quote_in": 350,
    "grow": 260,  # the card opens to make room for the verdict
    "stamp_delay": 160,
    "stamp": 450,
    "details_delay": 420,  # explanation and sources, once the card is open
    "details_in": 350,
    "compact": 400,
    "exit": 300,
    "end_in": 500,
}

# Caption pages: at most two lines of about this many characters.
CAPTION_LINE_CHARS = 30
CAPTION_LINES = 2
CAPTION_PAUSE_MS = 700
CAPTION_LINGER_MS = 600


@dataclass(frozen=True)
class Layout:
    mode: str  # "stack" | "fill"
    video: Box  # where the scaled source lands on the canvas (may exceed it in fill mode)
    header: Box
    caption: Box
    cards: Box
    anchor: str  # "top" | "bottom": which edge of `cards` the stack grows from


def layout_for(width: int, height: int) -> Layout:
    """Place the source and the text areas for a source of `width` x `height` (display size)."""

    if width <= 0 or height <= 0:
        raise ValueError("video size must be positive")
    aspect = width / height
    header = Box(SAFE.x, SAFE.y, SAFE.w, 64)
    if aspect <= FILL_MAX_ASPECT:
        scale = max(CANVAS_W / width, CANVAS_H / height)
        vw, vh = _even(width * scale), _even(height * scale)
        video = Box((CANVAS_W - vw) // 2, (CANVAS_H - vh) // 2, vw, vh)
        caption = Box(SAFE.x, SAFE.bottom - CAPTION_H, SAFE.w, CAPTION_H)
        cards_top = 700
        cards = Box(SAFE.x, cards_top, SAFE.w, caption.y - GAP - cards_top)
        return Layout("fill", video, header, caption, cards, "bottom")

    vw, vh = CANVAS_W, _even(CANVAS_W / aspect)
    if vh > STACK_MAX_VIDEO_H:
        vh = STACK_MAX_VIDEO_H
        vw = _even(vh * aspect)
    # The video may run under the top tabs (it is picture, not text); the disclosure
    # label sits over its top-left corner inside the safe area.
    video_top = STACK_VIDEO_TOP
    video = Box((CANVAS_W - vw) // 2, video_top, vw, vh)
    caption = Box(SAFE.x, video.bottom + GAP, SAFE.w, CAPTION_H)
    cards_top = caption.bottom + GAP
    cards = Box(SAFE.x, cards_top, SAFE.w, SAFE.bottom - cards_top)
    return Layout("stack", video, header, caption, cards, "top")


def _even(value: float) -> int:
    rounded = int(round(value))
    return rounded + (rounded % 2)


@dataclass
class CardTiming:
    id: str
    appear: int
    verdict_at: int
    compact_at: int
    exit_at: int


def schedule(cards: list[Card], duration_ms: int, end_start_ms: int | None = None) -> list[CardTiming]:
    """Timings for `cards` (already filtered to included ones). See the module docstring."""

    ordered = sorted(cards, key=lambda card: (card.start_ms, card.id))
    end_start = duration_ms if end_start_ms is None else end_start_ms
    timings: list[CardTiming] = []
    previous_ready: int | None = None
    for card in ordered:
        appear = card.start_ms
        if previous_ready is not None and appear < previous_ready:
            latest = max(card.start_ms, card.end_ms - 300)
            appear = min(previous_ready, latest)
        appear = min(appear, max(0, end_start - MIN_QUOTE_MS - VERDICT_DELAY_MS))
        verdict = max(card.end_ms, appear + MIN_QUOTE_MS) + VERDICT_DELAY_MS
        verdict = min(verdict, end_start)
        timings.append(CardTiming(card.id, appear, verdict, end_start, end_start))
        previous_ready = verdict + MIN_READ_MS

    for index, timing in enumerate(timings):
        nxt = timings[index + 1].appear if index + 1 < len(timings) else end_start
        timing.compact_at = max(timing.appear, min(nxt, timing.verdict_at + HOLD_MS, end_start))
        # A card pushed out before its verdict was due still stamps, at the last moment.
        if timing.verdict_at > timing.compact_at - EARLY_STAMP_MS:
            timing.verdict_at = max(timing.appear, min(timing.verdict_at, timing.compact_at - EARLY_STAMP_MS))
    for index, timing in enumerate(timings):
        pusher = index + MAX_CHIPS
        timing.exit_at = timings[pusher].compact_at if pusher < len(timings) else end_start
        timing.exit_at = max(timing.exit_at, timing.compact_at)
    return timings


@dataclass
class CaptionWord:
    text: str
    start: int
    end: int


@dataclass
class CaptionPage:
    start: int
    end: int
    lines: list[list[CaptionWord]] = field(default_factory=list)


def caption_pages(turns: list[Turn], duration_ms: int) -> list[CaptionPage]:
    """Split the transcript into short caption pages that follow speech."""

    pages: list[CaptionPage] = []
    for turn in turns:
        lines: list[list[CaptionWord]] = [[]]
        last_end: int | None = None

        def close() -> None:
            words = [word for line in lines for word in line]
            if words:
                pages.append(CaptionPage(words[0].start, words[-1].end, [line for line in lines if line]))

        for word in turn.words:
            text = word.text.strip()
            if not text or word.start_ms >= duration_ms:
                continue
            item = CaptionWord(text, word.start_ms, min(word.end_ms, duration_ms))
            line = lines[-1]
            length = sum(len(w.text) + 1 for w in line) + len(text)
            paused = last_end is not None and word.start_ms - last_end >= CAPTION_PAUSE_MS
            if paused:
                close()
                lines = [[item]]
            elif line and length > CAPTION_LINE_CHARS:
                if len(lines) >= CAPTION_LINES:
                    close()
                    lines = [[item]]
                else:
                    lines.append([item])
            else:
                line.append(item)
            last_end = item.end
        close()

    pages.sort(key=lambda page: page.start)
    for index, page in enumerate(pages):
        limit = pages[index + 1].start if index + 1 < len(pages) else duration_ms
        page.end = max(page.end, min(page.end + CAPTION_LINGER_MS, limit))
        page.end = min(page.end, limit) if limit > page.start else page.end
    return pages


def end_card_ms(source_count: int) -> int:
    return min(END_CARD_MAX_MS, END_CARD_BASE_MS + END_CARD_PER_SOURCE_MS * source_count)


def _host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host.removeprefix("www.")


def unique_sources(cards: list[Card]) -> list[dict[str, str]]:
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for card in cards:
        for source in card.sources:
            key = source.name.lower()
            if key in seen:
                continue
            seen.add(key)
            host = _host(source.url)
            out.append({"name": source.name, "host": host if host and host.lower() != source.name.lower() else ""})
    return out


def _tidy(text: str) -> str:
    """Collapse whitespace and keep a number with its unit (`2 %`) on one line."""

    return re.sub(r"(\d) (%|‰)", "\\1\u00a0\\2", " ".join(text.split()))


def short_claim(card: Card, limit: int = 70) -> str:
    text = " ".join((card.claim or card.quote).split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1].rsplit(" ", 1)[0]
    return cut.rstrip(",;:.") + "…"


@dataclass
class Timeline:
    fps: int
    duration_ms: int
    total_ms: int
    end_start_ms: int
    layout: Layout
    draft: bool
    reviewed: bool
    cards: list[dict]
    captions: list[CaptionPage]
    sources: list[dict[str, str]]
    anim: dict[str, int] = field(default_factory=lambda: dict(ANIM))

    @property
    def frame_count(self) -> int:
        return math.ceil(self.total_ms * self.fps / 1000)

    def to_scene(self) -> dict:
        return {
            "canvas": {"w": CANVAS_W, "h": CANVAS_H},
            "fps": self.fps,
            "duration_ms": self.duration_ms,
            "total_ms": self.total_ms,
            "end_start_ms": self.end_start_ms,
            "layout": {
                "mode": self.layout.mode,
                "anchor": self.layout.anchor,
                "video": asdict(self.layout.video),
                "header": asdict(self.layout.header),
                "caption": asdict(self.layout.caption),
                "cards": asdict(self.layout.cards),
                "safe": asdict(SAFE),
            },
            "draft": self.draft,
            "reviewed": self.reviewed,
            "max_chips": MAX_CHIPS,
            "cards": self.cards,
            "captions": [asdict(page) for page in self.captions],
            "sources": self.sources,
            "anim": self.anim,
        }


def build_timeline(cards_file: CardsFile, *, draft: bool = False, fps: int = FPS) -> Timeline:
    included = cards_file.included()
    duration = cards_file.video.duration_ms
    sources = unique_sources(included)
    end_ms = end_card_ms(len(sources))
    timings = {timing.id: timing for timing in schedule(included, duration)}
    speakers = cards_file.speakers
    scene_cards = []
    for card in included:
        timing = timings[card.id]
        scene_cards.append(
            {
                "id": card.id,
                "speaker": speakers.get(card.speaker_id, "").strip(),
                "quote": _tidy(card.quote),
                "claim": short_claim(card),
                "verdict": card.verdict,
                "label": VERDICT_LABELS[card.verdict],
                "explanation": _tidy(card.explanation),
                "sources": [source.name for source in card.sources],
                "appear": timing.appear,
                "verdict_at": timing.verdict_at,
                "compact_at": timing.compact_at,
                "exit_at": timing.exit_at,
            }
        )
    return Timeline(
        fps=fps,
        duration_ms=duration,
        total_ms=duration + end_ms,
        end_start_ms=duration,
        layout=layout_for(cards_file.video.width, cards_file.video.height),
        draft=draft,
        reviewed=bool(included) and all(card.reviewed for card in included),
        cards=scene_cards,
        captions=caption_pages(cards_file.transcript, duration),
        sources=sources,
    )


def _windows(timeline: Timeline) -> list[tuple[int, int]]:
    """Time spans (ms) during which something on screen moves continuously."""

    a = timeline.anim
    spans: list[tuple[int, int]] = []
    for card in timeline.cards:
        spans.append((card["appear"], card["appear"] + a["quote_in"]))
        spans.append((card["verdict_at"], card["verdict_at"] + a["grow"]))
        stamp = card["verdict_at"] + a["stamp_delay"]
        spans.append((stamp, stamp + a["stamp"]))
        details = card["verdict_at"] + a["details_delay"]
        spans.append((details, details + a["details_in"]))
        spans.append((card["compact_at"], card["compact_at"] + a["compact"]))
        spans.append((card["exit_at"], card["exit_at"] + a["exit"]))
    spans.append((timeline.end_start_ms, timeline.end_start_ms + a["end_in"]))
    return spans


def _events(timeline: Timeline) -> list[int]:
    """Instants (ms) at which the picture changes in a step: caption words and pages."""

    points: list[int] = []
    for page in timeline.captions:
        points.append(page.start)
        points.append(page.end)
        for line in page.lines:
            for word in line:
                points.append(word.start)
    return points


def frames_to_capture(timeline: Timeline) -> list[int]:
    """Indexes of the frames whose picture may differ from the frame before.

    Frame `i` shows time `i * 1000 / fps`. A frame is captured when it falls inside
    an animation window (or one frame after it, to land on the final pose), or when
    a step event happened since the previous frame. Every other frame repeats the
    last captured picture. Frame 0 is always captured.
    """

    fps = timeline.fps
    count = timeline.frame_count
    needed = {0}

    def frame_at(ms: float) -> int:
        return math.ceil(ms * fps / 1000 - 1e-9)

    for start, end in _windows(timeline):
        first = max(0, frame_at(start))
        last = min(count - 1, frame_at(end) + 1)
        needed.update(range(first, last + 1))
    for point in _events(timeline):
        index = frame_at(point)
        if 0 <= index < count:
            needed.add(index)
    return sorted(needed)
