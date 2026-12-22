"""Everything render decides before drawing, in integer output frames.

Pure functions of `cards.json` and the source size, so they are unit-tested. The
canvas scene (`scene/scene.html`) only draws what this module decides, following
`design/TIKTOK-MOTION.md` ("En foco").

Clocks: card and word times in `cards.json` are source milliseconds. They are
snapped up to source frames and mapped once to output frames through `TimeMap`,
which knows about the single hold at the lead verdict (see `timemap.py`).

Schedule per included card, in output frames:
- `appear`: the quote panel comes in when the quote starts being said, unless the
  previous finding still needs reading time; then it waits ("keep the previous
  finding while the next speech is captioned"). Captions always follow speech.
- `hit`: the verdict stamp. At least `AIR_FRAMES` after the quote's last word and
  `QUOTE_MIN_FRAMES` after the quote appeared. Never early; late only when waiting.
- `ready`: `hit` + reveal + reading budget: max(`editorial.read_min_s`, words x
  `editorial.read_s_per_word`), by default 75 frames or 12 per explanation word.
  When the findings would hold the last frame more than `editorial.max_overrun_s`
  after the source ends, every budget is cut by one factor, never below
  `editorial.read_floor_s` (`plan_schedule`).
- `leave`: the panel fades over the `PANEL_FADE` frames before the next quote or
  the recap.
After the source ends the last frame holds until every finding has been read,
then the recap (one page per four findings or three publishers) closes the video.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field
from urllib.parse import urlsplit

from factclip import editorial
from factclip.cards import VERDICT_LABELS, Card, CardsFile
from factclip.timemap import TimeMap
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


# Meaningful pixels stay inside x 60-930, y 170-1540: 150 px clear of the right
# action column, 170 px of the top tabs, 380 px of the bottom account/caption area.
SAFE = Box(60, 170, 870, 1370)
FILL_MAX_ASPECT = 0.85
WINDOW = Box(0, 300, CANVAS_W, 608)  # 16:9 window for horizontal sources, 8 px seam below

STYLES = ("pulso", "indice", "noche")
DEFAULT_STYLE = "pulso"
VERDICT_ORDER = ("refuted", "misleading", "supported", "uncertain")  # shape index in the scene

# Edit timing (frames at 30 fps).
HOOK_FRAMES = 54
HOOK_CLEAR = 47
AIR_FRAMES = 4
QUOTE_MIN_FRAMES = 36
HOLD_FRAMES = 12
HOLD_HANDLE_MS = 70  # no speech this close to the hold boundary (room for the 3 ms fades)
PANEL_FADE = 7
REVEAL_FRAMES = 6
READ_MIN_FRAMES = 75
READ_FRAMES_PER_WORD = 12
END_PAGE_FRAMES = 150
END_ROWS_PER_PAGE = 4
END_SOURCES_PER_PAGE = 3
SLOTS_PER_PAGE = 4

# Captions: pages of 2-5 words, cleared at phrase end.
CAPTION_MAX_WORDS = 5
CAPTION_MAX_CHARS = 24
CAPTION_PAUSE_MS = 600
CAPTION_MIN_FRAMES = 10
_PHRASE_END = re.compile(r"[.,;:?!…]['\")»]*$")
_NUMBERISH = re.compile(r"^[\d.,]+$")
_NUMBER_WORDS = {
    "un", "uno", "una", "dos", "tres", "cuatro", "cinco", "seis", "siete", "ocho", "nueve", "diez",
    "once", "doce", "quince", "veinte", "treinta", "cuarenta", "cincuenta", "sesenta", "setenta",
    "ochenta", "noventa", "cien", "ciento", "doscientos", "doscientas", "trescientos", "trescientas",
    "cuatrocientos", "quinientos", "seiscientos", "setecientos", "ochocientos", "novecientos",
    "mil", "millón", "millones", "por",
}
# A caption page does not end on these when it can move them to the next page.
_FUNCTION_WORDS = {
    "a", "al", "con", "de", "del", "el", "en", "la", "las", "lo", "los", "por", "para", "que", "se", "sin",
    "su", "sus", "un", "una", "y", "o", "e", "ni", "mi", "tu", "le", "les", "nos", "me", "te",
}

# Sound cues: peak offset (dB) from the speech peak, after loudness calibration.
CUE_LEVELS = {"whoosh": -18.0, "impact_hold": -10.0, "impact": -16.0, "tick_low": -21.0, "tick_high": -21.0, "chime": -18.0}
CUE_REPEAT_FRAMES = 30


@dataclass(frozen=True)
class Layout:
    mode: str  # "fill" (vertical source covers the frame) | "stack" (16:9 window)
    video: Box  # where the scaled source lands (may exceed the canvas in fill mode)


def layout_for(width: int, height: int) -> Layout:
    if width <= 0 or height <= 0:
        raise ValueError("video size must be positive")
    aspect = width / height
    if aspect <= FILL_MAX_ASPECT:
        scale = max(CANVAS_W / width, CANVAS_H / height)
        vw, vh = _even(width * scale), _even(height * scale)
        return Layout("fill", Box((CANVAS_W - vw) // 2, (CANVAS_H - vh) // 2, vw, vh))
    # Contain in the window: cropping a wide shot could change its context.
    if aspect >= WINDOW.w / WINDOW.h:
        vw, vh = WINDOW.w, min(WINDOW.h, _even(WINDOW.w / aspect))
    else:
        vw, vh = min(WINDOW.w, _even(WINDOW.h * aspect)), WINDOW.h
    return Layout("stack", Box((CANVAS_W - vw) // 2, WINDOW.y + (WINDOW.h - vh) // 2, vw, vh))


def _even(value: float) -> int:
    rounded = int(round(value))
    return rounded + (rounded % 2)


def source_frames(duration_ms: int, fps: int = FPS) -> int:
    return max(1, round(duration_ms * fps / 1000))


def words_of(turns: list[Turn], duration_ms: int) -> list[tuple[str, int, int]]:
    out = []
    for turn in turns:
        for word in turn.words:
            text = word.text.strip()
            if text and word.start_ms < duration_ms:
                out.append((text, word.start_ms, min(max(word.end_ms, word.start_ms), duration_ms)))
    out.sort(key=lambda item: item[1])
    return out


def natural_hit(card: Card, timemap: TimeMap) -> int:
    """Earliest stamp frame for `card` on the output clock: after the speech and the quote's reading time."""

    start = timemap.event_ms(card.start_ms)
    end = timemap.event_ms(card.end_ms)
    return max(end + AIR_FRAMES, start + QUOTE_MIN_FRAMES)


def plan_hold(
    cards: list[Card], words: list[tuple[str, int, int]], frames: int, fps: int = FPS, *, enabled: bool = True
) -> TimeMap:
    """The time map: one hold at the lead card's stamp when it lands in a clean pause."""

    plain = TimeMap(fps, frames)
    if not enabled or not cards:
        return plain
    at = natural_hit(cards[0], plain)
    if not 1 <= at < frames - 1:
        return plain
    boundary_ms = at * 1000 / fps
    for _, start, end in words:
        if start < boundary_ms + HOLD_HANDLE_MS and end > boundary_ms - HOLD_HANDLE_MS:
            return plain
    return TimeMap(fps, frames, at, HOLD_FRAMES)


@dataclass(frozen=True)
class Pacing:
    read_min: int = READ_MIN_FRAMES
    per_word: float = READ_FRAMES_PER_WORD
    max_overrun: int = 180
    floor: int = 45

    @classmethod
    def from_editorial(cls, edit, fps: int = FPS) -> "Pacing":
        return cls(
            read_min=round(edit.read_min_s * fps),
            per_word=edit.read_s_per_word * fps,
            max_overrun=round(edit.max_overrun_s * fps),
            floor=round(min(edit.read_floor_s, edit.read_min_s) * fps),
        )


def read_budget(card: Card, pacing: Pacing = Pacing()) -> int:
    """Reading frames after the reveal, before any cap."""

    return max(pacing.read_min, round(pacing.per_word * len(card.explanation.split())))


def read_frames(card: Card, pacing: Pacing = Pacing()) -> int:
    return REVEAL_FRAMES + read_budget(card, pacing)


@dataclass
class Slot:
    id: str
    appear: int
    hit: int
    ready: int
    leave: int = 0


def schedule(cards: list[Card], timemap: TimeMap, budgets: list[int] | None = None) -> tuple[list[Slot], int]:
    """Slots for the included cards (in order) and the frame the recap starts.

    `budgets` are the reading frames per card after the reveal (default: `read_budget`).
    """

    if budgets is None:
        budgets = [read_budget(card) for card in cards]
    slots: list[Slot] = []
    previous_ready: int | None = None
    for card in cards:
        start = timemap.event_ms(card.start_ms)
        hit = natural_hit(card, timemap)
        appear = start if previous_ready is None else max(start, previous_ready + PANEL_FADE)
        if appear > start:
            hit = max(hit, appear + QUOTE_MIN_FRAMES)
        slot = Slot(card.id, appear, hit, hit + REVEAL_FRAMES + budgets[len(slots)])
        slots.append(slot)
        previous_ready = slot.ready
    end_start = timemap.output_frames
    if slots:
        end_start = max(end_start, slots[-1].ready + PANEL_FADE)
    for index, slot in enumerate(slots):
        slot.leave = slots[index + 1].appear if index + 1 < len(slots) else end_start
    return slots, end_start


@dataclass
class PacingInfo:
    natural_overrun: int  # frames the last frame would be held with full reading times
    overrun: int  # frames it is held after the cap
    cap: int
    factor: float  # 1.0 when no budget was cut
    over_cap: bool  # still over the cap with every budget at the floor
    budgets: list[int] = field(default_factory=list)
    natural_budgets: list[int] = field(default_factory=list)


def plan_schedule(cards: list[Card], timemap: TimeMap, pacing: Pacing = Pacing()) -> tuple[list[Slot], int, PacingInfo]:
    """`schedule` with the overrun cap: cut every reading budget by one factor until the held tail fits."""

    natural = [read_budget(card, pacing) for card in cards]
    slots, end_start = schedule(cards, timemap, natural)
    natural_overrun = max(0, end_start - timemap.output_frames)
    info = PacingInfo(natural_overrun, natural_overrun, pacing.max_overrun, 1.0, False, natural, natural)
    if natural_overrun <= pacing.max_overrun:
        return slots, end_start, info

    def budgets_at(k: float) -> list[int]:
        return [max(min(pacing.floor, b), round(b * k)) for b in natural]

    def overrun_at(k: float) -> tuple[int, list[Slot], int]:
        trial_slots, trial_end = schedule(cards, timemap, budgets_at(k))
        return max(0, trial_end - timemap.output_frames), trial_slots, trial_end

    low, high = 0.0, 1.0
    for _ in range(20):
        mid = (low + high) / 2
        if overrun_at(mid)[0] <= pacing.max_overrun:
            low = mid
        else:
            high = mid
    overrun, slots, end_start = overrun_at(low)
    info.overrun, info.factor, info.budgets = overrun, low, budgets_at(low)
    info.over_cap = overrun > pacing.max_overrun
    return slots, end_start, info


@dataclass
class CaptionWord:
    text: str
    start: int  # output frame the word becomes active
    end: int  # output frame its speech ends


@dataclass
class CaptionPage:
    start: int
    end: int
    words: list[CaptionWord] = field(default_factory=list)


def _keep_together(left: str, right: str) -> bool:
    """Quantities stay with their unit: `800 viviendas`, `dos por ciento`, `10 %`."""

    bare = left.lower().strip(",.;:¿?¡!")
    nxt = right.lower().strip(",.;:¿?¡!")
    if _PHRASE_END.search(left):
        return False
    return bool(_NUMBERISH.match(bare)) or bare in _NUMBER_WORDS or nxt in {"%", "por", "ciento", "mil", "millones"}


def group_words(texts: list[str], gaps: list[bool]) -> list[list[int]]:
    """Group word indexes into caption pages. `gaps[i]` marks a pause before word i."""

    pages: list[list[int]] = []
    current: list[int] = []
    for i, text in enumerate(texts):
        if current:
            chars = sum(len(texts[j]) + 1 for j in current) + len(text)
            together = _keep_together(texts[current[-1]], text)
            full = len(current) >= CAPTION_MAX_WORDS or chars > CAPTION_MAX_CHARS
            phrase = len(current) >= 2 and _PHRASE_END.search(texts[current[-1]])
            if gaps[i] or phrase or (full and not (together and len(current) < CAPTION_MAX_WORDS + 1)):
                carry: list[int] = []
                if not gaps[i] and not phrase:
                    while len(current) > 2 and texts[current[-1]].lower() in _FUNCTION_WORDS:
                        carry.insert(0, current.pop())
                pages.append(current)
                current = carry
        current.append(i)
    if current:
        pages.append(current)
    # A lone trailing word joins the page before it when that stays short.
    merged: list[list[int]] = []
    for page in pages:
        if (
            merged
            and len(page) == 1
            and not gaps[page[0]]
            and len(merged[-1]) < CAPTION_MAX_WORDS
            and not _PHRASE_END.search(texts[merged[-1][-1]])
            and sum(len(texts[j]) + 1 for j in merged[-1] + page) <= CAPTION_MAX_CHARS + 4
        ):
            merged[-1] = merged[-1] + page
        else:
            merged.append(page)
    return merged


def caption_pages(turns: list[Turn], timemap: TimeMap, duration_ms: int) -> list[CaptionPage]:
    pages: list[CaptionPage] = []
    for turn in turns:
        words = [w for w in turn.words if w.text.strip() and w.start_ms < duration_ms]
        if not words:
            continue
        texts = [w.text.strip() for w in words]
        gaps = [i > 0 and w.start_ms - words[i - 1].end_ms >= CAPTION_PAUSE_MS for i, w in enumerate(words)]
        for group in group_words(texts, gaps):
            items = [
                CaptionWord(texts[j], timemap.event_ms(words[j].start_ms), timemap.event_ms(min(words[j].end_ms, duration_ms)))
                for j in group
            ]
            for a, b in zip(items, items[1:]):
                b.start = max(b.start, a.start)
            pages.append(CaptionPage(items[0].start, max(w.end for w in items), items))
    pages.sort(key=lambda page: page.start)
    for index, page in enumerate(pages):
        limit = pages[index + 1].start if index + 1 < len(pages) else None
        page.end = max(page.end, page.start + CAPTION_MIN_FRAMES)
        if limit is not None:
            page.end = min(page.end, limit)
        page.end = max(page.end, page.start + 1)
    return [page for page in pages if page.end > page.start]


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


@dataclass
class Cue:
    kind: str
    frame: int
    level_db: float  # peak relative to the speech peak


def plan_cues(slots: list[Slot], bars: list[bool], hold_card: int | None, hook: bool, end_start: int, total: int) -> list[Cue]:
    raw: list[Cue] = []
    if hook:
        raw.append(Cue("whoosh", 0, CUE_LEVELS["whoosh"]))
    for index, slot in enumerate(slots):
        raw.append(Cue("whoosh", slot.hit - 3, CUE_LEVELS["whoosh"]))
        held = index == hold_card
        raw.append(Cue("impact", slot.hit + 4, CUE_LEVELS["impact_hold" if held else "impact"]))
        if bars[index]:
            raw.append(Cue("tick_low", slot.hit + 11, CUE_LEVELS["tick_low"]))
            raw.append(Cue("tick_high", slot.hit + 24, CUE_LEVELS["tick_high"]))
    raw.append(Cue("chime", end_start + 19, CUE_LEVELS["chime"]))
    kept: list[Cue] = []
    last: dict[str, int] = {}
    for cue in sorted(raw, key=lambda cue: cue.frame):
        if not 0 <= cue.frame < total:
            continue
        if cue.frame - last.get(cue.kind, -10**9) < CUE_REPEAT_FRAMES:
            continue
        last[cue.kind] = cue.frame
        kept.append(cue)
    return kept


@dataclass
class Timeline:
    fps: int
    timemap: TimeMap
    duration_ms: int
    end_start: int
    total_frames: int
    layout: Layout
    style: str
    draft: bool
    reviewed: bool
    low_motion: bool
    punch_at: int | None
    hook: dict | None
    cards: list[dict]
    slots: list[Slot]
    captions: list[CaptionPage]
    end: dict
    cues: list[Cue]
    series: str
    cover_source_frame: int
    pacing: PacingInfo | None = None

    @property
    def frame_count(self) -> int:
        return self.total_frames

    @property
    def tail_frames(self) -> int:
        return self.total_frames - self.timemap.output_frames

    def to_scene(self, *, cover: bool = False) -> dict:
        return {
            "fps": self.fps,
            "frames": self.total_frames,
            "endStart": self.end_start,
            "wide": self.layout.mode == "stack",
            "video": asdict(self.layout.video),
            "style": STYLES.index(self.style),
            "draft": self.draft,
            "reviewed": self.reviewed,
            "lowMotion": self.low_motion,
            "series": self.series,
            "hook": self.hook,
            "cards": self.cards,
            "captions": [asdict(page) for page in self.captions],
            "end": self.end,
            "progressInScene": cover,
        }


def build_timeline(
    cards_file: CardsFile, *, draft: bool = False, style: str = DEFAULT_STYLE, low_motion: bool = False, fps: int = FPS
) -> Timeline:
    if style not in STYLES:
        raise ValueError(f"style must be one of {', '.join(STYLES)}")
    included = cards_file.included()
    duration = cards_file.video.duration_ms
    frames = source_frames(duration, fps)
    words = words_of(cards_file.transcript, duration)
    edit = cards_file.editorial
    timemap = plan_hold(included, words, frames, fps, enabled=edit.freeze and not low_motion)
    slots, end_start, pacing_info = plan_schedule(included, timemap, Pacing.from_editorial(edit, fps))
    captions = caption_pages(cards_file.transcript, timemap, duration)

    total_cards = len(included)
    scene_cards = []
    bars_flags = []
    for index, (card, slot) in enumerate(zip(included, slots)):
        compare = card.compare if card.compare is not None and card.compare.drawable() else None
        bars = None
        if compare is not None:
            said, data = float(compare.said or 0), float(compare.data or 0)
            top = max(said, data)
            bars = {
                "said": editorial.format_measure(said, compare.unit),
                "data": editorial.format_measure(data, compare.unit),
                "labels": ["Dijo", " ".join((compare.data_label or compare.source).split())],
                "ratio": [said / top, data / top],
            }
            source = f"Fuente · {compare.source.strip()}" + (f" · {compare.period.strip()}" if compare.period.strip() else "")
        elif card.sources:
            source = f"Fuente · {card.sources[0].name}"
        else:
            source = "Sin fuente citada"
        bars_flags.append(bars is not None)
        speaker = cards_file.speakers.get(card.speaker_id, "").strip()
        kicker = f"{index + 1:02d}  /  {total_cards:02d}     LO QUE DIJO" + (f" {speaker.upper()}" if speaker else "")
        scene_cards.append(
            {
                "id": card.id,
                "n": index + 1,
                "shape": VERDICT_ORDER.index(card.verdict),
                "label": VERDICT_LABELS[card.verdict],
                "kicker": kicker,
                "quote": "“" + _tidy(card.quote) + "”",
                "topic": editorial.topic(card),
                "explanation": _tidy(card.explanation),
                "source": source,
                "bars": bars,
                "appear": slot.appear,
                "hit": slot.hit,
                "leave": slot.leave,
            }
        )

    hook = None
    if edit.hook and included:
        before, figure, after = editorial.split_hook(editorial.hook_question(cards_file))
        first_speech = min([page.start for page in captions] + [slots[0].appear])
        hook = {
            "kicker": editorial.hook_kicker(cards_file),
            "pre": before,
            "number": figure,
            "post": after,
            "compact": first_speech < HOOK_FRAMES,
            # A compact hook sits under the caption lane, or above it when a quote panel
            # would already be on screen there.
            "above": slots[0].appear < HOOK_FRAMES,
            "clear": HOOK_CLEAR,
            "end": HOOK_FRAMES,
        }

    sources = unique_sources(included)
    pages = max(1, math.ceil(total_cards / END_ROWS_PER_PAGE), math.ceil(len(sources) / END_SOURCES_PER_PAGE))
    rows = [{"shape": VERDICT_ORDER.index(c.verdict), "label": VERDICT_LABELS[c.verdict], "topic": editorial.topic(c)} for c in included]
    end = {
        "heading": editorial.recap_heading(total_cards),
        "cta": editorial.cta(cards_file),
        "pages": [
            {
                "start": end_start + page * END_PAGE_FRAMES,
                "rows": rows[page * END_ROWS_PER_PAGE:(page + 1) * END_ROWS_PER_PAGE],
                "sources": sources[page * END_SOURCES_PER_PAGE:(page + 1) * END_SOURCES_PER_PAGE],
                "of": pages,
            }
            for page in range(pages)
        ],
    }
    total = end_start + pages * END_PAGE_FRAMES
    hold_card = 0 if timemap.hold_at is not None and included else None
    punch_at = slots[0].hit if hold_card is not None and edit.punch and not low_motion else None
    cover_frame = timemap.source_frame(slots[0].hit) if slots else timemap.source_frames - 1
    return Timeline(
        fps=fps,
        timemap=timemap,
        duration_ms=duration,
        end_start=end_start,
        total_frames=total,
        layout=layout_for(cards_file.video.width, cards_file.video.height),
        style=style,
        draft=draft,
        reviewed=bool(included) and all(card.reviewed for card in included),
        low_motion=low_motion,
        punch_at=punch_at,
        hook=hook,
        cards=scene_cards,
        slots=slots,
        captions=captions,
        end=end,
        cues=plan_cues(slots, bars_flags, hold_card, hook is not None, end_start, total),
        series=editorial.series(cards_file),
        cover_source_frame=cover_frame,
        pacing=pacing_info,
    )


def describe_length(timeline: Timeline) -> list[str]:
    """Lines for the review printout: how long the video is and where the time goes."""

    fps = timeline.fps
    tm = timeline.timemap

    def sec(frames: int) -> str:
        return f"{frames / fps:.1f} s"

    held = timeline.end_start - tm.output_frames
    recap = timeline.total_frames - timeline.end_start
    parts = [f"{sec(tm.source_frames)} clip"]
    if tm.hold_frames:
        parts.append(f"{sec(tm.hold_frames)} freeze at the first verdict")
    if held > 0:
        parts.append(f"{sec(held)} last frame held for reading")
    parts.append(f"{sec(recap)} recap")
    lines = [f"{sec(timeline.total_frames)} ({timeline.total_frames} frames) = " + " + ".join(parts)]
    info = timeline.pacing
    if info is None or not info.budgets:
        return lines
    reads = ", ".join(f"{card['id']} {b / fps:.1f} s" for card, b in zip(timeline.cards, info.budgets))
    lines.append(f"reading time per finding after its stamp: {reads}")
    if info.factor < 1.0:
        lines.append(
            f"reading times cut to {info.factor:.0%} so the held tail stays under {sec(info.cap)} "
            f"(it would have been {sec(info.natural_overrun)}); editorial.max_overrun_s sets the cap"
        )
    if info.over_cap:
        lines.append(
            f"still {sec(info.overrun)} of held tail with every reading time at the floor: drop a finding "
            "(include: false) or shorten the explanations"
        )
    elif held > 0 and info.factor == 1.0:
        lines.append("the last finding needs reading time after the clip ends; shorter copy shortens the tail")
    return lines
