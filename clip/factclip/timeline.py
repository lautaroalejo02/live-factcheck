"""Everything render decides before drawing, in integer output frames.

Pure functions of `cards.json` and the source size, so they are unit-tested. The
canvas scene (`scene/scene.html`) only draws what this module decides, following
`design/TIKTOK-V2.md` ("Al dato"): hear the exact words, read the judgment on
that statement, see the one fact behind it.

Clocks: card and word times in `cards.json` are source milliseconds. They are
snapped up to source frames and mapped once to output frames through `TimeMap`,
which knows every inserted still (see `timemap.py`).

Per included card (a "beat"), on the source clock first:
- V (the verdict) is at least AIR_FRAMES after the quote's last word and
  QUOTE_MIN_FRAMES after the quote started. When other speech runs through that
  boundary, the finding waits for the next clean gap (no word within the air
  before it or the handle after it) or the end of the clip: it is "delayed", and
  its subject line shows the card's `excerpt` so it is clear which statement it answers.
- The beat needs (D - V) + budget frames: 42 from V to D (48 when the clip has one
  finding), then max(90, read_min_s, evidence words x read_s_per_word) of evidence.
- A gap at V shorter than that gets a still for the missing frames: the neutral
  frame V - 1 (a delayed finding: its own claim's V - 1) with silent audio, then the
  source resumes. Speech is never frozen and no word is dropped or moved.
- After the last finding, if the rest of the clip has no words the last fact stays
  until the end; otherwise the clip plays out and the last finding comes back as
  the end card. Either way the final sourced fact is the end card.
When the stills would add more than `editorial.max_overrun_s`, every reading time
above the floor is cut by one factor (`plan_schedule`); review warns when the floor
still leaves too much.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field

from factclip import editorial
from factclip.cards import Card, CardsFile, Framing
from factclip.timemap import Insert, TimeMap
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


# Working TikTok exclusion zones: top bar y 0-179, right rail x 900-1079, bottom
# account/caption/audio y 1500-1919, left gutter x 0-59. Every letter and outline
# stays inside x [60, 900), y [180, 1500); copy is centered on x 480.
SAFE = Box(60, 180, 840, 1320)
FACE_SAFE = Box(100, 260, 780, 540)  # the whole head stays inside x 100-880, y 260-800
EYE_TARGET = (500, 552)
FIT_MAX_HEIGHT = 1320
CONTAIN_CENTER = (540, 630)

STYLES = ("pulso", "indice", "noche")
DEFAULT_STYLE = "pulso"
VERDICT_ORDER = ("refuted", "misleading", "supported", "uncertain")  # shape index in the scene

# Edit timing (frames at 30 fps).
HOOK_MIN_FRAMES = 45  # a full hook needs this clean lead-in; else a compact one through frame 45
AIR_FRAMES = 4
QUOTE_MIN_FRAMES = 36
VERDICT_TO_FACT = 42
VERDICT_TO_FACT_SINGLE = 48
SETTLE_FRAMES = 8  # the judgment moves aside over the 8 frames before D
READ_FLOOR_FRAMES = 90
HANDLE_MS = 70  # no speech this close after a cut (room for the 3 ms fades)
EXTEND_MAX_FRAMES = 45  # a leftover gap shorter than this keeps the fact on screen
CAPTION_LINGER = 18  # a page stays this long after its last word, unless the next page comes first
CAPTION_PAUSE_MS = 600
PULSE_WINDOW = 30  # at most three highlight changes in any 30 frames
PULSE_MAX = 3
POP_MIN_FRAMES = 5

_PHRASE_END = re.compile(r"[.,;:?!…]['\")»]*$")
_NUMBERISH = re.compile(r"^[\d.,]+%?$")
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
TOGETHER_MAX_CHARS = 20  # a quantity may stretch a page past 15 characters, up to this

# Sound cues (design/TIKTOK-V2.md, "Motion and audio"): peak dBFS before mastering, then
# 6 dB further under the speech, which render brings to about -16 LUFS.
CUE_OFFSET_DB = -6.0
CUES = {
    # kind: (frame offset from its anchor, start Hz, end Hz, duration ms, peak dBFS)
    "hook": (5, 640.0, 950.0, 74.0, -22.0),
    "impact_low": (4, 210.0, 89.0, 190.0, -12.0),
    "impact_high": (4, 1160.0, 520.0, 45.0, -21.0),
    "fact": (5, 760.0, 760.0, 112.0, -20.0),
}


# ---------------------------------------------------------------- framing


@dataclass(frozen=True)
class Placement:
    """Where the scaled source lands on the 1080x1920 canvas (ffmpeg side)."""

    mode: str  # fill | fit | contain
    scale: float
    w: int  # scaled source size, even
    h: int
    x: int  # top-left on the canvas, even; negative when the source is cropped
    y: int
    blur: bool  # a blurred, dimmed cover copy fills the canvas behind
    eye: tuple[float, float]  # where the reviewer's eye midpoint lands

    def canvas_to_source(self, x: float, y: float) -> tuple[float, float]:
        return (x - self.x) / self.scale, (y - self.y) / self.scale

    def visible_source(self, src_w: int, src_h: int) -> tuple[float, float, float, float]:
        """Source rectangle (x0, y0, x1, y1) that ends up on the canvas."""

        x0, y0 = self.canvas_to_source(0, 0)
        x1, y1 = self.canvas_to_source(CANVAS_W, CANVAS_H)
        return max(0.0, x0), max(0.0, y0), min(float(src_w), x1), min(float(src_h), y1)


def _even(value: float) -> int:
    return 2 * round(value / 2)


def _clamp(value: float, low: float, high: float) -> float:
    return max(low, min(high, value))


def _axis(target: float, scaled: int, canvas: int) -> int:
    """A long axis is clamped so the source covers the canvas; a short axis stays inside it."""

    if scaled >= canvas:
        return _even(_clamp(target, canvas - scaled, 0))
    return _even(_clamp(target, 0, canvas - scaled))


def placement_for(width: int, height: int, framing: Framing | None = None) -> Placement:
    """The crop and fill rule of design/TIKTOK-V2.md, step 1-3, for one shot."""

    if width <= 0 or height <= 0:
        raise ValueError("video size must be positive")
    framing = framing or Framing()
    ex, ey = framing.focus_x * width, framing.focus_y * height
    cover = max(CANVAS_W / width, CANVAS_H / height)
    if framing.mode == "contain":
        scale = min(CANVAS_W / width, CANVAS_W / height)
        w, h = _even(width * scale), _even(height * scale)
        x, y = _even(CONTAIN_CENTER[0] - w / 2), _even(CONTAIN_CENTER[1] - h / 2)
        return Placement("contain", scale, w, h, x, y, True, (x + ex * scale, y + ey * scale))
    if framing.mode == "fit":
        scale = min(cover, max(CANVAS_W / width, FIT_MAX_HEIGHT / height))
        blur = True
    else:
        scale, blur = cover, False
    w, h = _even(width * scale), _even(height * scale)
    x = _axis(EYE_TARGET[0] - scale * ex, w, CANVAS_W)
    y = _axis(EYE_TARGET[1] - scale * ey, h, CANVAS_H)
    blur = blur and (w < CANVAS_W or h < CANVAS_H)
    return Placement(framing.mode, scale, w, h, x, y, blur, (x + ex * scale, y + ey * scale))


# ---------------------------------------------------------------- schedule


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


def frame_of_ms(ms: float, fps: int = FPS) -> int:
    return math.ceil(ms * fps / 1000 - 1e-9)


def natural_verdict(card: Card, fps: int = FPS) -> int:
    """Earliest verdict frame on the source clock: after the speech and the quote's reading time."""

    return max(frame_of_ms(card.end_ms, fps) + AIR_FRAMES, frame_of_ms(card.start_ms, fps) + QUOTE_MIN_FRAMES)


def is_clean(boundary: int, words: list[tuple[str, int, int]], fps: int = FPS) -> bool:
    """No word in the air before the boundary or the handle after it."""

    at = boundary * 1000 / fps
    before = at - AIR_FRAMES * 1000 / fps + 1e-3
    return not any(start < at + HANDLE_MS and end > before for _, start, end in words)


def clean_boundary(earliest: int, words: list[tuple[str, int, int]], frames: int, fps: int = FPS) -> int:
    """The first clean boundary at or after `earliest`; the end of the clip if none."""

    candidates = {earliest} | {frame_of_ms(end, fps) + AIR_FRAMES for _, _, end in words}
    for boundary in sorted(c for c in candidates if c >= earliest):
        if boundary >= frames:
            return frames
        if is_clean(boundary, words, fps):
            return boundary
    return frames


def speech_after(boundary: int, words: list[tuple[str, int, int]], frames: int, fps: int = FPS) -> int:
    """The last frame of clean air after `boundary` (exclusive): where the next word's handle begins."""

    at = boundary * 1000 / fps
    starts = [start for _, start, _ in words if start >= at]
    if not starts:
        return frames
    return max(boundary, min(frames, math.floor((min(starts) - HANDLE_MS) * fps / 1000)))


@dataclass(frozen=True)
class Pacing:
    read_min: int = 75
    per_word: float = 12
    max_overrun: int = 450
    floor: int = READ_FLOOR_FRAMES
    freeze: bool = True

    @classmethod
    def from_editorial(cls, edit, fps: int = FPS) -> "Pacing":
        return cls(
            read_min=round(edit.read_min_s * fps),
            per_word=edit.read_s_per_word * fps,
            max_overrun=round(edit.max_overrun_s * fps),
            floor=max(READ_FLOOR_FRAMES, round(edit.read_floor_s * fps)),
            freeze=edit.freeze,
        )


def read_budget(card: Card, pacing: Pacing = Pacing()) -> int:
    """Evidence frames from D, before any cap: max(90, read_min, words x per_word)."""

    return max(READ_FLOOR_FRAMES, pacing.floor, pacing.read_min, math.ceil(pacing.per_word * editorial.evidence_words(card)))


@dataclass
class Beat:
    id: str
    card: int  # index in the included cards
    v: int  # output frame of the verdict impact
    d: int  # output frame the evidence (dato) appears
    end: int  # output frame the evidence leaves
    boundary: int  # source frame the beat starts at
    still: int  # source frame of the neutral still
    inserted: int  # still frames inserted for this beat
    delayed: bool
    budget: int
    reprise: bool = False  # the end card repeating the last finding after more speech


@dataclass
class _Plan:
    inserts: list[Insert]
    beats: list[dict]


def _place(cards: list[Card], words: list[tuple[str, int, int]], frames: int, fps: int, budgets: list[int], freeze: bool) -> _Plan:
    vd = VERDICT_TO_FACT_SINGLE if len(cards) == 1 else VERDICT_TO_FACT
    inserts: list[Insert] = []
    beats: list[dict] = []
    cursor = 0
    for index, card in enumerate(cards):
        natural = natural_verdict(card, fps)
        length = vd + budgets[index]
        boundary = clean_boundary(max(natural, cursor), words, frames, fps)
        still = max(0, min(natural, frames) - 1)
        delayed = boundary > natural
        if not freeze and boundary < frames:
            # No stills: wait for a gap long enough to hold the whole beat, else the tail.
            while boundary < frames and speech_after(boundary, words, frames, fps) - boundary < length:
                boundary = clean_boundary(boundary + 1, words, frames, fps)
            delayed = boundary > natural
        if delayed and freeze:
            played, held = 0, length  # its own neutral still: the footage now shows other speech
        else:
            gap = speech_after(boundary, words, frames, fps) - boundary
            played = min(gap, length)
            held = length - played
        if boundary >= frames:
            played, held = 0, length
        insert_index = None
        if held > 0:
            inserts.append(Insert(boundary, still if delayed or boundary >= frames else max(0, boundary - 1), held))
            insert_index = len(inserts) - 1
        beats.append({"index": index, "boundary": boundary, "still": still, "held": held, "played": played,
                      "delayed": delayed, "length": length, "vd": vd, "insert": insert_index})
        cursor = boundary + played
    return _Plan(inserts, beats)


@dataclass
class PacingInfo:
    inserted: int  # still frames with full reading times
    overrun: int  # still frames after the cap
    cap: int
    factor: float  # 1.0 when no budget was cut
    over_cap: bool  # still over the cap with every budget at the floor
    budgets: list[int] = field(default_factory=list)
    natural_budgets: list[int] = field(default_factory=list)


def plan_schedule(
    cards: list[Card], words: list[tuple[str, int, int]], frames: int, fps: int = FPS, pacing: Pacing = Pacing()
) -> tuple[TimeMap, list[Beat], PacingInfo]:
    """Beats and the time map, with the cap on inserted stills."""

    natural = [read_budget(card, pacing) for card in cards]

    def budgets_at(k: float) -> list[int]:
        return [max(min(pacing.floor, b), round(b * k)) for b in natural]

    def held(plan: _Plan) -> int:
        return sum(insert.frames for insert in plan.inserts)

    plan = _place(cards, words, frames, fps, natural, pacing.freeze)
    info = PacingInfo(held(plan), held(plan), pacing.max_overrun, 1.0, False, natural, natural)
    if held(plan) > pacing.max_overrun:
        low, high = 0.0, 1.0
        for _ in range(20):
            mid = (low + high) / 2
            if held(_place(cards, words, frames, fps, budgets_at(mid), pacing.freeze)) <= pacing.max_overrun:
                low = mid
            else:
                high = mid
        plan = _place(cards, words, frames, fps, budgets_at(low), pacing.freeze)
        info.overrun, info.factor, info.budgets = held(plan), low, budgets_at(low)
        info.over_cap = info.overrun > pacing.max_overrun
    budgets = info.budgets

    # The end card: the last fact stays to the end, or comes back after the remaining speech.
    reprise = None
    if plan.beats:
        last = plan.beats[-1]
        resume = last["boundary"] + last["played"]
        if any(start * fps / 1000 >= resume for _, start, _ in words) and resume < frames:
            reprise = Insert(frames, frames - 1, budgets[-1])
            plan.inserts.append(reprise)
    timemap = TimeMap(fps, frames, tuple(plan.inserts))

    beats: list[Beat] = []
    for item in plan.beats:
        card = cards[item["index"]]
        if item["insert"] is not None:
            v = timemap.insert_start(item["insert"])
        else:
            v = timemap.event_frame(item["boundary"])
        end = v + item["length"]
        beats.append(Beat(card.id, item["index"], v, v + item["vd"], end, item["boundary"], item["still"],
                          item["held"], item["delayed"], budgets[item["index"]]))
    # The last fact stays to the end when nothing is said after it. Elsewhere a short leftover
    # gap keeps the fact up rather than flashing bare footage before the next words.
    for index, (beat, item) in enumerate(zip(beats, plan.beats)):
        if index + 1 == len(beats) and reprise is None:
            beat.end = timemap.output_frames
            continue
        speech = timemap.event_frame(speech_after(item["boundary"] + item["played"], words, frames, fps))
        next_start = beats[index + 1].v if index + 1 < len(beats) else timemap.output_frames
        if 0 < speech - beat.end < EXTEND_MAX_FRAMES and speech <= next_start:
            beat.end = speech
    if reprise is not None:
        last = beats[-1]
        start = timemap.insert_start(len(timemap.inserts) - 1)
        beats.append(Beat(last.id, last.card, start, start, timemap.output_frames, frames, frames - 1,
                          reprise.frames, False, reprise.frames, reprise=True))
    return timemap, beats, info


# ---------------------------------------------------------------- captions


@dataclass
class CaptionWord:
    text: str
    start: int  # output frame the word is spoken
    end: int  # output frame its speech ends
    hl: int = 0  # output frame its highlight begins (shared by a grouped run of quick words)


@dataclass
class CaptionPage:
    start: int
    end: int
    words: list[CaptionWord] = field(default_factory=list)


def _keep_together(left: str, right: str) -> bool:
    """Quantities stay with their unit: `800 casas`, `dos por ciento`, `10 %`."""

    bare = left.lower().strip(",.;:¿?¡!")
    nxt = right.lower().strip(",.;:¿?¡!")
    if _PHRASE_END.search(left):
        return False
    return bool(_NUMBERISH.match(bare)) or bare in _NUMBER_WORDS or nxt in {"%", "por", "ciento", "mil", "millones"}


def group_words(texts: list[str], gaps: list[bool]) -> list[list[int]]:
    """Group word indexes into caption pages of 1-3 words and about 15 characters.

    `gaps[i]` marks a pause before word i. Pages break at pauses and phrase ends,
    keep a quantity with its unit (up to TOGETHER_MAX_CHARS) and avoid ending on a
    function word."""

    limit_words, limit_chars = editorial.CAPTION_MAX_WORDS, editorial.CAPTION_MAX_CHARS
    pages: list[list[int]] = []
    current: list[int] = []
    def quantity_span(i: int) -> int:
        n = 1
        while i + n < len(texts) and n < limit_words and not gaps[i + n] and _keep_together(texts[i + n - 1], texts[i + n]):
            n += 1
        return n

    for i, text in enumerate(texts):
        if current:
            chars = sum(len(texts[j]) + 1 for j in current) + len(text)
            together = _keep_together(texts[current[-1]], text) and chars <= TOGETHER_MAX_CHARS
            full = len(current) >= limit_words or chars > limit_chars
            phrase = _PHRASE_END.search(texts[current[-1]])
            span = quantity_span(i)
            no_room = span > 1 and len(current) + span > limit_words  # start the quantity on a fresh page
            if gaps[i] or phrase or no_room or (full and not (together and len(current) < limit_words)):
                carry: list[int] = []
                if not gaps[i] and not phrase:
                    if not no_room and len(current) > 1 and _keep_together(texts[current[-1]], text):
                        carry.insert(0, current.pop())  # a quantity moves to the page of its unit
                    room = limit_words - (span if no_room else 1)
                    while len(current) > 1 and len(carry) < room and texts[current[-1]].lower() in _FUNCTION_WORDS:
                        carry.insert(0, current.pop())
                pages.append(current)
                current = carry
        current.append(i)
    if current:
        pages.append(current)
    return pages


def _pulse_groups(page: CaptionPage, onsets: list[int]) -> None:
    """Set each word's highlight onset. A word that comes too soon after the last change
    (under POP_MIN_FRAMES, or a fourth change within PULSE_WINDOW frames) joins the
    current highlight instead of starting its own: no more than three pulses a second."""

    current = page.words[0].start
    for index, word in enumerate(page.words):
        if index == 0:
            word.hl = current
            if not onsets or onsets[-1] != current:
                onsets.append(current)
            continue
        quick = word.start - current < POP_MIN_FRAMES
        crowded = len(onsets) >= PULSE_MAX and word.start - onsets[-PULSE_MAX] < PULSE_WINDOW
        if quick or crowded:
            word.hl = current
            continue
        current = word.start
        word.hl = current
        onsets.append(current)


def caption_pages(turns: list[Turn], timemap: TimeMap, duration_ms: int, beats: list[Beat] | None = None) -> list[CaptionPage]:
    beats = beats or []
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
    verdicts = sorted(beat.v for beat in beats)
    for index, page in enumerate(pages):
        last_end = max(page.end, page.words[-1].start + 1)
        end = last_end + CAPTION_LINGER
        upcoming = next((v for v in verdicts if v >= page.start), None)
        if upcoming is not None and upcoming - last_end <= QUOTE_MIN_FRAMES:
            end = upcoming  # keep the claim's last page through V - 1
        if index + 1 < len(pages):
            end = min(end, pages[index + 1].start)
        if upcoming is not None:
            end = min(end, upcoming)
        page.end = max(end, page.start + 1)
    kept = [page for page in pages if not any(beat.v <= page.start < beat.end for beat in beats)]
    onsets: list[int] = []
    for page in kept:
        _pulse_groups(page, onsets)
    return kept


# ---------------------------------------------------------------- cues


@dataclass
class Cue:
    kind: str
    frame: int
    level_db: float  # peak dBFS on the mixed track


def plan_cues(beats: list[Beat], hook: bool, total: int, speech: list[tuple[int, int]] | None = None, fps: int = FPS) -> list[Cue]:
    """The cue track on the output clock. A cue that would land on a spoken word is muted."""

    raw: list[Cue] = []
    if hook:
        raw.append(Cue("hook", CUES["hook"][0], CUES["hook"][4] + CUE_OFFSET_DB))
    for beat in beats:
        if beat.reprise:
            continue
        for kind in ("impact_low", "impact_high"):
            raw.append(Cue(kind, beat.v + CUES[kind][0], CUES[kind][4] + CUE_OFFSET_DB))
        raw.append(Cue("fact", beat.d + CUES["fact"][0], CUES["fact"][4] + CUE_OFFSET_DB))
    kept = []
    for cue in sorted(raw, key=lambda cue: (cue.frame, cue.kind)):
        if not 0 <= cue.frame < total:
            continue
        length = math.ceil(CUES[cue.kind][3] * fps / 1000)
        if any(start < cue.frame + length and end > cue.frame for start, end in speech or []):
            continue
        kept.append(cue)
    return kept


# ---------------------------------------------------------------- the timeline


@dataclass
class Timeline:
    fps: int
    timemap: TimeMap
    duration_ms: int
    total_frames: int
    placement: Placement
    style: str
    draft: bool
    reviewed: bool
    low_motion: bool
    hook: dict | None
    cards: list[dict]
    beats: list[Beat]
    captions: list[CaptionPage]
    cues: list[Cue]
    flag: str
    end_card: tuple[int, int] | None  # output frames [start, end) of the final sourced fact
    cover_source_frame: int
    cover: dict | None
    pacing: PacingInfo | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def frame_count(self) -> int:
        return self.total_frames

    def to_scene(self, *, cover: bool = False) -> dict:
        return {
            "fps": self.fps,
            "frames": self.total_frames,
            "style": STYLES.index(self.style),
            "draft": self.draft,
            "reviewed": self.reviewed,
            "lowMotion": self.low_motion,
            "flag": self.flag,
            "hook": self.hook,
            "cards": self.cards,
            "beats": [asdict(beat) for beat in self.beats],
            "captions": [asdict(page) for page in self.captions],
            "cover": self.cover if cover else None,
        }


def scene_card(card: Card, delayed: bool) -> dict:
    shown = editorial.pair(card)
    word = card.word
    return {
        "id": card.id,
        "shape": VERDICT_ORDER.index(card.verdict),
        "word": ["NO SE PUEDE", "SABER"] if word == "NO SE PUEDE SABER" else [word],
        "subject": editorial.subject(card, delayed),
        "pair": shown,
        "fact": None if shown else editorial.fact_lines(card.explanation),
        "credit": editorial.credit(card),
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
    timemap, beats, pacing_info = plan_schedule(included, words, frames, fps, Pacing.from_editorial(edit, fps))
    captions = caption_pages(cards_file.transcript, timemap, duration, beats)
    total = timemap.output_frames

    scene_cards = []
    for index, card in enumerate(included):
        delayed = any(beat.delayed for beat in beats if beat.card == index and not beat.reprise)
        scene_cards.append(scene_card(card, delayed))

    hook = None
    question = editorial.hook_question(cards_file) if included else ""
    if edit.hook and included:
        first_speech = min([page.start for page in captions] + [beats[0].v])
        compact = first_speech < HOOK_MIN_FRAMES
        before, figure, after = editorial.split_hook(question)
        hook = {
            "lines": editorial.hook_lines(question),
            "compact": compact,
            "inline": [before, figure, after],
            "end": HOOK_MIN_FRAMES if compact else first_speech,
        }
    cover = None
    if included:
        cover = {"lines": editorial.cover_lines(question), "card": 0}

    end_card = None
    if beats:
        last = beats[-1]
        end_card = (last.v if last.reprise else last.d, last.end)

    speech = [(word.start, max(word.end, word.start + 1)) for page in captions for word in page.words]
    warnings = list(editorial.copy_problems(cards_file))
    for beat in beats:
        if beat.delayed and not beat.reprise and not included[beat.card].excerpt.strip():
            warnings.append(f"{beat.id} finding is delayed past other speech; add an `excerpt` so viewers know which statement it answers")
    if pacing_info.over_cap:
        warnings.append(
            f"the stills add {pacing_info.overrun / fps:.1f} s, over editorial.max_overrun_s "
            f"({pacing_info.cap / fps:.1f} s); split the clip into separate reviewed cuts"
        )
    lead_still = beats[0].still if beats else frames - 1
    return Timeline(
        fps=fps,
        timemap=timemap,
        duration_ms=duration,
        total_frames=total,
        placement=placement_for(cards_file.video.width, cards_file.video.height, cards_file.framing),
        style=style,
        draft=draft,
        reviewed=bool(included) and all(card.reviewed for card in included),
        low_motion=low_motion,
        hook=hook,
        cards=scene_cards,
        beats=beats,
        captions=captions,
        cues=plan_cues(beats, hook is not None, total, speech, fps),
        flag=editorial.flag_text(cards_file),
        end_card=end_card,
        cover_source_frame=lead_still,
        cover=cover,
        pacing=pacing_info,
        warnings=warnings,
    )


def describe_length(timeline: Timeline) -> list[str]:
    """Lines for the review printout: how long the video is and where the time goes."""

    fps = timeline.fps
    tm = timeline.timemap

    def sec(frames: int) -> str:
        return f"{frames / fps:.1f} s"

    parts = [f"{sec(tm.source_frames)} clip"]
    if tm.inserted:
        parts.append(f"{sec(tm.inserted)} of stills")
    lines = [f"{sec(timeline.total_frames)} ({timeline.total_frames} frames) = " + " + ".join(parts)]
    for beat in timeline.beats:
        what = "end card (repeats the last finding after the remaining speech)" if beat.reprise else (
            "verdict " + ("delayed to the next clean gap" if beat.delayed else "after its words")
        )
        held = f", {sec(beat.inserted)} still of source {beat.still / fps:.2f} s" if beat.inserted else ", no still (clean gap)"
        lines.append(f"{beat.id}: {what} at {beat.v / fps:.2f} s, fact at {beat.d / fps:.2f} s, until {beat.end / fps:.2f} s{held}")
    if timeline.end_card:
        start, end = timeline.end_card
        lines.append(f"end card (final sourced fact): {start / fps:.2f}-{end / fps:.2f} s")
    info = timeline.pacing
    if info is not None and info.factor < 1.0:
        lines.append(
            f"reading times cut to {info.factor:.0%} so the stills stay under {sec(info.cap)} "
            f"(they would have been {sec(info.inserted)}); editorial.max_overrun_s sets the cap"
        )
    if info is not None and info.over_cap:
        lines.append(f"still {sec(info.overrun)} of stills with every reading time at the floor: use separate reviewed cuts")
    return lines
