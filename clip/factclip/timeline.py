"""Everything render decides before drawing, in integer output frames.

Pure functions of `cards.json` and the source size, so they are unit-tested. The
canvas scene (`scene/scene.html`) only draws what this module decides, following
`design/TIKTOK-V2.md` ("Al dato") and its amendments: who said it and when, the
claim in their words, the judgment on that statement, the one fact behind it, and a
final card that stands alone.

Clocks: card and word times in `cards.json` are source milliseconds. The cut
(`cards.cut`, `cut.py`) moves them to the in point; they are snapped up to frames
and mapped once to output frames through `TimeMap`, which knows every still.

Per included card (a "beat"), on the cut's clock:
- V (the verdict) is at least AIR_FRAMES after the quote's last word and
  QUOTE_MIN_FRAMES after the quote started.
- The beat needs (D - V) + budget (+ the context line) frames: 42 from V to D (48
  with a single finding), max(90, read_min_s, evidence words x read_s_per_word) of
  evidence, then max(75, words x read_s_per_word) for the context line.
- A finding mid-speech shows in a clean gap when the gap plus a still of at most
  `editorial.max_still_s` (0.9 s) holds it. Otherwise it waits for the out point.
- The claim that ends the heard speech, and every finding that waited, run back to
  back after it over the source picture with its sound muted: no fragment after the
  verdict is heard. Then the final card (3 s). When the source picture runs out,
  its last frame is held under the rest.
"""

from __future__ import annotations

import math
import re
from dataclasses import asdict, dataclass, field

from factclip import editorial
from factclip.cards import Card, CardsFile, Framing
from factclip.cut import CutFrames, cut_view, outside_cut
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
OPEN_FRAMES = 45  # the large opening, then it settles into the claim bar
BAR_MOVE_FRAMES = 8
FINAL_FRAMES = 90  # the final card
CONTEXT_MIN_FRAMES = 75
VERDICT_TARGET_FRAMES = 330  # the verdict should land by about 11 s (a soft 7-11 s range)
VERDICT_HARD_FRAMES = 360  # past about 12 s the cut should start later
TOTAL_TARGET_FRAMES = (540, 750)  # 18-25 s for one claim
COVER_BEFORE_END_MS = 300  # the cover frame: near the end of the lead quote
PUNCH_FIRST = 1.04
PUNCH_SECOND = 1.08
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
        scale = min(cover, max(CANVAS_W / width, FIT_MAX_HEIGHT / height)) * framing.zoom
        blur = True
    else:
        scale, blur = cover * framing.zoom, False
    w, h = _even(width * scale), _even(height * scale)
    x = _axis(EYE_TARGET[0] - scale * ex, w, CANVAS_W)
    y = _axis(EYE_TARGET[1] - scale * ey, h, CANVAS_H)
    blur = blur and (w < CANVAS_W or h < CANVAS_H)
    return Placement(framing.mode, scale, w, h, x, y, blur, (x + ex * scale, y + ey * scale))




def upscale(placement: Placement, zoom: float = PUNCH_SECOND) -> float:
    """How much a source pixel is enlarged at the tightest punch-in."""

    return placement.scale * zoom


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
    """The first clean boundary at or after `earliest`; `frames` (the end of the speech) if none."""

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
    floor: int = READ_FLOOR_FRAMES
    max_still: int = 27  # longest frozen frame mid-video (editorial.max_still_s)
    max_stills: int = 450  # all mid-video stills together (editorial.max_overrun_s)

    @classmethod
    def from_editorial(cls, edit, fps: int = FPS) -> "Pacing":
        return cls(
            read_min=round(edit.read_min_s * fps),
            per_word=edit.read_s_per_word * fps,
            floor=max(READ_FLOOR_FRAMES, round(edit.read_floor_s * fps)),
            max_still=0 if not edit.freeze else round(edit.max_still_s * fps),
            max_stills=round(edit.max_overrun_s * fps),
        )


def read_budget(card: Card, pacing: Pacing = Pacing()) -> int:
    """Evidence frames from D: max(90, read_min, words x per_word)."""

    return max(READ_FLOOR_FRAMES, pacing.floor, pacing.read_min, math.ceil(pacing.per_word * editorial.evidence_words(card)))


def context_budget(card: Card, pacing: Pacing = Pacing()) -> int:
    """Frames of the optional context line after the fact (0 when it is off)."""

    line = editorial.context_line(card)
    if not line:
        return 0
    return max(CONTEXT_MIN_FRAMES, math.ceil(pacing.per_word * len(line.split())))


@dataclass
class Beat:
    id: str
    card: int  # index in the included cards
    v: int  # output frame of the verdict impact
    d: int  # output frame the evidence (dato) appears
    end: int  # output frame the beat leaves
    boundary: int  # source frame (cut clock) the beat starts at
    still: int  # source frame of the neutral still
    inserted: int  # still frames inserted for this beat
    delayed: bool
    budget: int
    ctx: int | None = None  # output frame the context line appears, when the card has one
    tail: bool = False  # after the out point, over the muted source
    final: bool = False  # the shareable final card


@dataclass
class PacingInfo:
    stills: int  # frozen frames inserted mid-video (each under max_still)
    hold: int  # frames under the final beats after the source ran out
    tail_footage: int  # source frames played muted after the out point
    final: int  # frames of the final card
    deferred: list[str] = field(default_factory=list)  # findings moved after the out point
    budgets: list[int] = field(default_factory=list)
    max_still: int = 0


def plan_schedule(
    cards: list[Card],
    words: list[tuple[str, int, int]],
    speech_end: int,
    available: int,
    fps: int = FPS,
    pacing: Pacing = Pacing(),
    lead: int = 0,
) -> tuple[TimeMap, list[Beat], PacingInfo]:
    """Beats and the time map on the cut's clock (amendment A6).

    `words` are the words heard (all before `speech_end`, the out point); `available` is how
    many source frames exist from the in point. A finding shows in a clean gap after its
    claim when the gap, plus a still of at most `max_still` frames, holds its whole beat;
    otherwise it waits for the out point. After the out point the beats run back to back
    over the source picture with its sound muted (no fragment is heard), then the final
    card. When the source runs out first, its last frame is held under the remaining beats.
    """

    vd = VERDICT_TO_FACT_SINGLE if len(cards) == 1 else VERDICT_TO_FACT
    budgets = [read_budget(card, pacing) for card in cards]
    lengths = [vd + budgets[i] + context_budget(card, pacing) for i, card in enumerate(cards)]
    inserts: list[Insert] = []
    placed: list[dict] = []
    tail: list[int] = []
    deferred: list[str] = []
    cursor = 0
    stills = 0
    for index, card in enumerate(cards):
        natural = natural_verdict(card, fps)
        if tail:  # once a finding waits for the out point, the later ones do too (order is kept)
            tail.append(index)
            continue
        boundary = clean_boundary(max(natural, cursor), words, speech_end, fps)
        after = speech_after(boundary, words, speech_end, fps) if boundary < speech_end else speech_end
        if after >= speech_end:
            tail.append(index)  # nothing is said after it: it opens the tail
            continue
        gap = after - boundary
        held = max(0, lengths[index] - gap)
        if held > pacing.max_still or stills + held > pacing.max_stills:
            tail.append(index)
            deferred.append(card.id)
            continue
        insert_index = None
        if held > 0:
            inserts.append(Insert(boundary, max(0, boundary - 1), held))
            insert_index = len(inserts) - 1
            stills += held
        placed.append({"index": index, "boundary": boundary, "held": held, "delayed": boundary > natural,
                       "insert": insert_index, "still": max(0, boundary - 1)})
        cursor = boundary + min(gap, lengths[index])
    shift = sum(insert.frames for insert in inserts)

    beats: list[Beat] = []
    probe = TimeMap(fps, max(1, available), tuple(inserts))
    for item in placed:
        index = item["index"]
        if item["insert"] is not None:
            v = probe.insert_start(item["insert"])
        else:
            v = probe.event_frame(item["boundary"])
        beats.append(_beat(cards[index], index, v, vd, budgets[index], lengths[index], pacing, item["boundary"],
                           item["still"], item["held"], item["delayed"]))
    # The tail: back to back after the claim that ends the speech, or after the out point.
    position = cursor
    for index in tail:
        card = cards[index]
        natural = natural_verdict(card, fps)
        boundary = clean_boundary(max(natural, position), words, speech_end, fps)
        quiet = boundary < speech_end and speech_after(boundary, words, speech_end, fps) >= speech_end
        source_v = boundary if quiet else max(position, speech_end)
        delayed = card.id in deferred or source_v > natural + AIR_FRAMES
        beats.append(_beat(card, index, source_v + shift, vd, budgets[index], lengths[index], pacing, source_v,
                           max(0, min(natural, available) - 1), 0, delayed, tail=True))
        position = source_v + lengths[index]
    last_end = max([b.end for b in beats], default=shift + min(speech_end, available))
    final_frames = FINAL_FRAMES if beats else 0
    total = last_end + final_frames
    needed = total - shift  # source frames the output plays (the stills add `shift`)
    played = min(available, needed)
    hold = needed - played
    if hold > 0:
        inserts.append(Insert(played, played - 1, hold))
    timemap = TimeMap(fps, max(1, played), tuple(inserts))
    if beats:
        beats.append(Beat(cards[lead].id, lead, last_end, last_end, total, played, played - 1, hold, False,
                          FINAL_FRAMES, final=True))
    # Short leftover gaps keep a mid-video fact up rather than flashing bare footage.
    for index, beat in enumerate(beats):
        if beat.tail or beat.final:
            continue
        nxt = beats[index + 1].v if index + 1 < len(beats) else timemap.output_frames
        speech = timemap.event_frame(speech_after(beat.boundary + (beat.end - beat.v) - beat.inserted, words, speech_end, fps))
        if 0 < speech - beat.end < EXTEND_MAX_FRAMES and speech <= nxt:
            beat.end = speech
    info = PacingInfo(stills=stills, hold=hold, tail_footage=max(0, played - speech_end), final=final_frames,
                      deferred=deferred, budgets=budgets, max_still=pacing.max_still)
    return timemap, beats, info


def _beat(card: Card, index: int, v: int, vd: int, budget: int, length: int, pacing: Pacing, boundary: int,
          still: int, held: int, delayed: bool, tail: bool = False) -> Beat:
    d = v + vd
    ctx = d + budget if editorial.context_line(card) else None
    return Beat(card.id, index, v, d, v + length, boundary, still, held, delayed, budget, ctx=ctx, tail=tail)


def punch_ins(beats: list[Beat], total: int, enabled: bool = True) -> list[tuple[int, float]]:
    """Zoom keyframes (output frame, scale) for the slow punch-ins on the same shot (A8).

    One push during the claim (1.00 to 1.04 up to the first verdict), one during the fact
    (to 1.08 by the final card), then held. Piecewise linear, a pure function of the beats."""

    if not enabled or not beats or total <= 1:
        return [(0, 1.0)]
    first = next((b for b in beats if not b.final), beats[0])
    final = next((b.v for b in beats if b.final), total)
    keys = [(0, 1.0), (max(1, first.v), PUNCH_FIRST)]
    if final > first.d:
        keys += [(first.d, PUNCH_FIRST), (final, PUNCH_SECOND)]
    if keys[-1][0] < total - 1:
        keys.append((total - 1, keys[-1][1]))
    out: list[tuple[int, float]] = []
    for frame, zoom in keys:
        if out and frame <= out[-1][0]:
            continue
        out.append((frame, zoom))
    return out


def zoom_at(keys: list[tuple[int, float]], frame: int) -> float:
    if frame <= keys[0][0]:
        return keys[0][1]
    for (f0, z0), (f1, z1) in zip(keys, keys[1:]):
        if frame <= f1:
            return z0 + (z1 - z0) * (frame - f0) / (f1 - f0)
    return keys[-1][1]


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
    """The cue track on the output clock. A cue that would land on a spoken word is muted.
    The final card adds no cue."""

    raw: list[Cue] = []
    if hook:
        raw.append(Cue("hook", CUES["hook"][0], CUES["hook"][4] + CUE_OFFSET_DB))
    for beat in beats:
        if beat.final:
            continue
        for kind in ("impact_low", "impact_high"):
            raw.append(Cue(kind, beat.v + CUES[kind][0], CUES[kind][4] + CUE_OFFSET_DB))
        raw.append(Cue("fact", beat.d + CUES["fact"][0], CUES["fact"][4] + CUE_OFFSET_DB))
        if beat.ctx is not None:
            raw.append(Cue("fact", beat.ctx + CUES["fact"][0], CUES["fact"][4] + CUE_OFFSET_DB))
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
    duration_ms: int  # of the source from the in point
    total_frames: int
    placement: Placement
    style: str
    draft: bool
    reviewed: bool
    low_motion: bool
    opening: dict | None
    cards: list[dict]
    beats: list[Beat]
    captions: list[CaptionPage]
    cues: list[Cue]
    identity: dict
    end_card: tuple[int, int] | None  # output frames [start, end) of the final card
    cover_source_frame: int  # absolute source frame (the in point added)
    cover: dict | None
    pacing: PacingInfo | None = None
    warnings: list[str] = field(default_factory=list)
    offset: int = 0  # first source frame played (the cut's in point)
    speech_end: int = 0  # cut-clock frame where source sound stops (the out point)
    zoom: list[tuple[int, float]] = field(default_factory=lambda: [(0, 1.0)])
    lead: int = 0
    cut: CutFrames | None = None
    quiet: int = 0  # output frames with no source speech (pauses under 0.7 s count as speech)

    @property
    def frame_count(self) -> int:
        return self.total_frames

    @property
    def hook(self) -> dict | None:
        return self.opening

    def to_scene(self, *, cover: bool = False) -> dict:
        final = next((beat for beat in self.beats if beat.final), None)
        return {
            "fps": self.fps,
            "frames": self.total_frames,
            "style": STYLES.index(self.style),
            "draft": self.draft,
            "reviewed": self.reviewed,
            "lowMotion": self.low_motion,
            "identity": self.identity,
            "opening": self.opening,
            "lead": self.lead,
            "cards": self.cards,
            "beats": [asdict(beat) for beat in self.beats],
            "captions": [asdict(page) for page in self.captions],
            "final": {"start": final.v, "card": final.card, "footer": [editorial.SOURCES_NOTE, editorial.DISCLOSURE]} if final else None,
            "cover": self.cover if cover else None,
        }


def scene_card(card: Card, delayed: bool) -> dict:
    kind = editorial.fact_kind(card)
    word = card.word
    return {
        "id": card.id,
        "shape": VERDICT_ORDER.index(card.verdict),
        "word": ["NO SE PUEDE", "SABER"] if word == "NO SE PUEDE SABER" else [word],
        "subject": editorial.subject(card, delayed),
        "kind": kind,
        "pair": editorial.pair(card) if kind == "pair" else None,
        "ba": editorial.before_after(card) if kind == "before_after" else None,
        "fact": editorial.fact_lines(card.explanation) if kind == "text" else None,
        "credit": editorial.credit_line(card),
        "context": editorial.context_line(card),
        "contextLabel": card.context_beat.label if card.context_beat is not None and card.context_beat.text.strip() else "",
    }


def opening_for(cards_file: CardsFile) -> dict | None:
    """The large opening and the claim bar it settles into (A3)."""

    if not cards_file.included():
        return None
    shown = editorial.opening(cards_file)
    text = shown["text"]
    if not text:
        return None
    width = 18 if shown["style"] == "claim" else 16
    lines = next((found for count in (1, 2, 3) if (found := editorial.balanced_lines(text, count, width))), None)
    lines = lines or editorial.balanced_lines(text, 3, 99) or [text]
    return {
        "style": shown["style"],
        "kicker": shown["kicker"],
        "text": text,
        "lines": lines,
        "large": bool(cards_file.editorial.hook),
        "end": OPEN_FRAMES if cards_file.editorial.hook else 0,
    }


def quiet_frames(captions: list[CaptionPage], total: int, merge: int = 21) -> int:
    """Output frames with no source speech; pauses shorter than `merge` frames count as speech."""

    spans = sorted((w.start, max(w.end, w.start + 1)) for page in captions for w in page.words)
    merged: list[list[int]] = []
    for start, end in spans:
        if merged and start - merged[-1][1] < merge:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return max(0, total - sum(min(end, total) - start for start, end in merged if start < total))


def build_timeline(
    cards_file: CardsFile, *, draft: bool = False, style: str = DEFAULT_STYLE, low_motion: bool = False, fps: int = FPS
) -> Timeline:
    if style not in STYLES:
        raise ValueError(f"style must be one of {', '.join(STYLES)}")
    view, cut = cut_view(cards_file, fps)
    included = view.included()
    duration = view.video.duration_ms
    speech_end = min(cut.speech_end, cut.available)
    words = words_of(view.transcript, min(duration, round(speech_end * 1000 / fps) + 1))
    edit = view.editorial
    lead_card = editorial.lead_card(view)
    lead = included.index(lead_card) if lead_card is not None else 0
    pacing = Pacing.from_editorial(edit, fps)
    timemap, beats, pacing_info = plan_schedule(included, words, speech_end, cut.available, fps, pacing, lead)
    captions = caption_pages(view.transcript, timemap, duration, beats)
    total = timemap.output_frames

    scene_cards = []
    for index, card in enumerate(included):
        delayed = any(beat.delayed for beat in beats if beat.card == index and not beat.final)
        scene_cards.append(scene_card(card, delayed))

    opening = opening_for(view)
    cover = None
    if included and opening is not None:
        cover = {"card": lead, "kicker": opening["kicker"], "lines": opening["lines"]}
    end_card = None
    final = next((beat for beat in beats if beat.final), None)
    if final is not None:
        end_card = (final.v, final.end)

    speech = [(word.start, max(word.end, word.start + 1)) for page in captions for word in page.words]
    warnings = list(editorial.copy_problems(view))
    for card in outside_cut(cards_file):
        warnings.append(f"{card.id} is outside the cut (in {cut.in_ms / 1000:.2f} s, out {cut.out_ms / 1000:.2f} s) and is not in the video")
    for beat in beats:
        if beat.delayed and not beat.final and not included[beat.card].excerpt.strip() and beat.card != lead:
            warnings.append(f"{beat.id} finding is delayed past other speech; add an `excerpt` so viewers know which statement it answers")
    for card_id in pacing_info.deferred:
        warnings.append(f"{card_id} needed a still over {pacing.max_still / fps:.1f} s; it is shown after the out point instead")
    first = next((beat for beat in beats if not beat.final), None)
    if first is not None and first.v > VERDICT_HARD_FRAMES:
        warnings.append(f"the verdict lands at {first.v / fps:.1f} s, past about {VERDICT_HARD_FRAMES / fps:.0f} s: "
                        "move cut.in_ms to a later clause start")
    if beats and not TOTAL_TARGET_FRAMES[0] <= total <= TOTAL_TARGET_FRAMES[1]:
        warnings.append(f"the video is {total / fps:.1f} s; the target for one claim is "
                        f"{TOTAL_TARGET_FRAMES[0] / fps:.0f}-{TOTAL_TARGET_FRAMES[1] / fps:.0f} s")
    if final is not None and pacing_info.hold > final.end - final.v + pacing.max_still:
        frozen = pacing_info.hold - (final.end - final.v)
        warnings.append(f"the source ends {frozen / fps:.1f} s before the final card: its last frame is frozen under the "
                        "fact; use a longer clip (the picture after the claim plays muted) or record the voice track")

    if edit.cover_ms is not None:
        cover_frame = frame_of_ms(edit.cover_ms, fps)
    elif lead_card is not None:
        cover_frame = frame_of_ms(max(lead_card.start_ms, lead_card.end_ms - COVER_BEFORE_END_MS), fps)
    else:
        cover_frame = 0
    cover_frame = max(0, min(cover_frame, cut.available - 1))
    return Timeline(
        fps=fps,
        timemap=timemap,
        duration_ms=duration,
        total_frames=total,
        placement=placement_for(view.video.width, view.video.height, view.framing),
        style=style,
        draft=draft,
        reviewed=bool(included) and all(card.reviewed for card in included),
        low_motion=low_motion,
        opening=opening,
        cards=scene_cards,
        beats=beats,
        captions=captions,
        cues=plan_cues(beats, bool(opening and opening["large"]), total, speech, fps),
        identity={
            "mark": " ".join(edit.series_mark.split()).upper(),
            "line": editorial.identity_line(view),
            "event": editorial.event_line(view),
            "label": editorial.flag_text(view),
        },
        end_card=end_card,
        cover_source_frame=cut.in_frame + cover_frame,
        cover=cover,
        pacing=pacing_info,
        warnings=warnings,
        offset=cut.in_frame,
        speech_end=speech_end,
        zoom=punch_ins(beats, total, view.framing.punch_in),
        lead=lead,
        cut=cut,
        quiet=quiet_frames(captions, total),
    )


def describe_structure(timeline: Timeline, cards_file: CardsFile | None = None) -> list[str]:
    """The video second by second, for the review printout (A12)."""

    fps = timeline.fps
    total = timeline.total_frames

    def s(frame: int) -> str:
        return f"{frame / fps:5.1f}"

    lines = []
    cut = timeline.cut
    if cut is not None and cut.enabled:
        lines.append(f"cut: source {cut.in_ms / 1000:.2f}-{cut.out_ms / 1000:.2f} s is heard "
                     f"({cut.speech_end / fps:.1f} s of speech); the source picture after it plays muted")
    identity = timeline.identity
    strip = " ".join(part for part in (f"[{identity['mark']}]" if identity["mark"] else "", identity["line"]) if part)
    extra = " / ".join(part for part in (identity["event"], identity["label"]) if part)
    lines.append(f"{s(0)}-{s(total)}  identity strip: {strip or '(empty: pass --speaker and --date)'}" + (f" / {extra}" if extra else ""))
    if timeline.opening is not None:
        o = timeline.opening
        what = f"{o['kicker']} {o['text']}".strip()
        if o["large"]:
            lines.append(f"{s(0)}-{s(o['end'])}  opening ({o['style']}), large: {what}")
        lines.append(f"{s(o['end'])}-{s(total)}  claim bar: {what} (stays when the verdict lands)")
    speech_pages = [page for page in timeline.captions]
    if speech_pages:
        lines.append(f"{s(speech_pages[0].start)}-{s(max(p.end for p in speech_pages))}  speech with captions "
                     f"(\"{' '.join(w.text for w in speech_pages[0].words)} …\")")
    for beat in timeline.beats:
        card = timeline.cards[beat.card]
        if beat.final:
            lines.append(f"{s(beat.v)}-{s(beat.end)}  final card: strip, claim, {card['word'][-1]}, "
                         f"{_fact_summary(card)}, {card['credit'] or 'NO SOURCE'}, series mark, "
                         f"\"{editorial.SOURCES_NOTE}\", \"{editorial.DISCLOSURE}\"")
            continue
        where = "after the out point, over the muted picture" if beat.tail else "in a pause"
        if beat.inserted:
            where += f", {beat.inserted / fps:.1f} s still"
        lines.append(f"{s(beat.v)}         verdict {' '.join(card['word'])} ({beat.id}, {where}"
                     + (", delayed" if beat.delayed else "") + ")")
        fact_end = beat.ctx if beat.ctx is not None else beat.end
        lines.append(f"{s(beat.d)}-{s(fact_end)}  fact: {_fact_summary(card)} · {card['credit'] or 'NO SOURCE'}")
        if beat.ctx is not None:
            lines.append(f"{s(beat.ctx)}-{s(beat.end)}  context: {card['context']}")
    first = next((beat for beat in timeline.beats if not beat.final), None)
    info = timeline.pacing
    stills = (info.stills if info else 0)
    hold = info.hold if info else 0
    if info is not None and info.tail_footage:
        lines.append(f"after the out point: {info.tail_footage / fps:.1f} s of the source picture, muted")
    lines.append(
        f"total {total / fps:.1f} s"
        + (f"; verdict at {first.v / fps:.1f} s (target 7-{VERDICT_TARGET_FRAMES / fps:.0f} s)" if first else "")
        + f"; mid-video stills {stills / fps:.1f} s (cap {info.max_still / fps if info else 0:.1f} s each)"
        + (f"; source ran out, last frame held {hold / fps:.1f} s under the fact and final card" if hold else "")
        + f"; silent (no source speech) {timeline.quiet / fps:.1f} s (a recorded voice can cover the fact and context)"
    )
    return lines


def _fact_summary(card: dict) -> str:
    if card.get("ba"):
        ba = card["ba"]
        return f"{ba['before']['period']}: {ba['before']['value']} → {ba['after']['period']}: {ba['after']['value']}"
    if card.get("pair"):
        p = card["pair"]
        return f"{p['unit']} Dijo {p['said']} / El dato {p['data']}"
    return " / ".join(card.get("fact") or [])


def describe_length(timeline: Timeline) -> list[str]:
    return describe_structure(timeline)
