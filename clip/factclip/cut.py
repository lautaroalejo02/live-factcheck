"""Where the video starts and ends in the source (amendment A1 in design/TIKTOK-V2.md).

A real draft opened on "Trabajo.", the tail of the sentence before the claim, and
ended after the verdict on "El análisis es muy simple: cuando". The cut fixes both:

- **In point**: the start of the sentence that leads into the lead claim, or of a
  clause inside it, never on a word that ends a previous sentence, and never inside the
  claim's own clause with its subject and time frame ("durante nuestra gestión no solo
  que no aumentó…": starting at "no solo" loses who and when). The verdict should land
  in `VERDICT_RANGE_MS` (7 to 11 s): the earliest start that does wins, else the claim's
  clause even if the verdict lands a little later. Only when the claim's clause would put
  the verdict past `VERDICT_HARD_MS` (about 12 s) does the cut start inside it, and the
  reasons say so.
- **Out point**: the end of the claim's sentence. A long run-on sentence ends at the
  first clause end after the claim instead. A following clause that qualifies the
  claim ("pero", "salvo", "sino", ... or the "sino" a "no solo" waits for) is kept,
  and `kept_clause` flags that choice for the reviewer.

Boundaries come from word timings: sentence punctuation, clause punctuation, pauses
and speaker changes. The proposal is stored in `cards.json` (`cut`) with its reasons;
a person moves `in_ms`/`out_ms` freely. `cut_view` turns a cards file into the same
file on the cut's clock, which is what the timeline schedules.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass

from factclip.cards import Card, CardsFile, Cut
from factclip import editorial
from factclip.editorial import lead_card
from factclip.transcript import Turn

FPS = 30
SENTENCE_PAUSE_MS = 700  # a pause this long ends a sentence even without punctuation
CLAUSE_PAUSE_MS = 250  # a pause this long separates clauses
PRE_ROLL_MS = 120  # room before the first word
POST_ROLL_MS = 150  # room after the last word
GAP_GUARD_MS = 30  # never start inside the previous word
HANDLE_MS = 70  # never end this close before the next word
VERDICT_RANGE_MS = (7_000, 11_000)  # where the verdict should land: a soft range
VERDICT_HARD_MS = 12_000  # past this, the cut may start inside the claim's clause
VERDICT_TARGET_MS = VERDICT_RANGE_MS[1]
RUN_ON_MS = 6_000  # a sentence that goes on this long after the claim ends at a clause
TOTAL_TARGET_MS = (18_000, 25_000)

_SENTENCE_END = re.compile(r"[.!?…]['\")»”]*$")
_CLAUSE_END = re.compile(r"[,;:—–-]['\")»”]*$")
# A clause starting with one of these qualifies what came before; dropping it can change
# the meaning of the claim, so the cut keeps it (and says so).
QUALIFIERS = (
    "pero", "aunque", "sino", "salvo", "excepto", "menos", "si", "siempre que", "a menos que", "mientras que",
    "aun así", "sin embargo", "solo si", "sólo si", "en cambio", "no obstante", "aunque sea",
)


@dataclass(frozen=True)
class W:
    text: str
    start: int
    end: int
    speaker: str


def words_in(turns: list[Turn]) -> list[W]:
    out = [W(w.text.strip(), w.start_ms, max(w.end_ms, w.start_ms), turn.speaker_id)
           for turn in turns for w in turn.words if w.text.strip()]
    out.sort(key=lambda w: (w.start, w.end))
    return out


def _bare(text: str) -> str:
    return re.sub(r"[^\wáéíóúüñ ]", "", text.lower())


def _sentence_break(prev: W, word: W) -> bool:
    return bool(_SENTENCE_END.search(prev.text)) or word.start - prev.end >= SENTENCE_PAUSE_MS or prev.speaker != word.speaker


def _clause_break(prev: W, word: W) -> bool:
    return _sentence_break(prev, word) or bool(_CLAUSE_END.search(prev.text)) or word.start - prev.end >= CLAUSE_PAUSE_MS


def quote_span(words: list[W], card: Card) -> tuple[int, int] | None:
    """Indexes of the first and last word of the card's quote (by its times)."""

    inside = [i for i, w in enumerate(words) if w.start >= card.start_ms - 60 and w.start < card.end_ms]
    if not inside:
        return None
    return inside[0], inside[-1]


def _core_start(words: list[W], q0: int, q1: int, cards: CardsFile) -> int:
    """First word of the claim's core inside the quote: where the claim headline starts
    (the last place its words occur in order). The quote's start when there is none."""

    head = editorial.tokens(editorial.headline(cards))
    if not head:
        return q0
    said = [editorial.tokens(w.text) for w in words]
    for i in range(q1, q0 - 1, -1):
        if head[0] not in said[i]:
            continue
        k, j = 1, i + 1
        while k < len(head) and j <= q1:
            if head[k] in said[j]:
                k += 1
            j += 1
        if k == len(head):
            return i
    return q0


# A clause that only sets the claim's subject or time frame belongs to the claim: "durante
# nuestra gestión," before "no solo que no aumentó el desempleo".
_FRAME = re.compile(
    r"^(?:durante|desde|en|con|bajo|a lo largo|hasta|entre|hoy|ahora|este|esta|estos|estas|nuestro|nuestra|"
    r"nuestros|nuestras|mi|mis|nosotros|yo|el gobierno|la gestión|el año|los últimos|las últimas)\b"
    r"|\b(?:gestión|gobierno|mandato|administración)\b"
)
FRAME_MAX_WORDS = 8


def _punct_break(prev: W, word: W) -> bool:
    """A clause boundary the speaker marked (sentence end, punctuation, a speaker change); a pause alone is not."""

    return _sentence_break(prev, word) or bool(_CLAUSE_END.search(prev.text))


def _claim_clause_start(words: list[W], sentence: int, core: int) -> int:
    """First word of the claim's own clause, with the subject and time frame that open it.

    Walks back from the core to the last marked clause boundary (a pause inside a phrase
    does not count), then over preceding short clauses that only set the frame
    ("durante nuestra gestión,"), never over a qualifier ("pese a lo que dicen,")."""

    start = core
    while start > sentence and not _punct_break(words[start - 1], words[start]):
        start -= 1
    while start > sentence:
        prev = start - 1
        while prev > sentence and not _punct_break(words[prev - 1], words[prev]):
            prev -= 1
        text = " ".join(_bare(w.text) for w in words[prev:start])
        if start - prev > FRAME_MAX_WORDS or _starts_with_qualifier(words, prev) or text.startswith("pese") \
                or not _FRAME.search(text):
            break
        start = prev
    return start


def _starts_with_qualifier(words: list[W], index: int) -> str:
    head = " ".join(_bare(w.text) for w in words[index:index + 3])
    for connector in QUALIFIERS:
        if head == connector or head.startswith(connector + " "):
            return connector
    return ""


def _clause_end(words: list[W], index: int) -> int:
    """Last word of the clause that contains `index`."""

    j = index
    while j + 1 < len(words) and not _clause_break(words[j], words[j + 1]):
        j += 1
    return j


def _sentence_end(words: list[W], index: int) -> int:
    j = index
    while j + 1 < len(words) and not _sentence_break(words[j], words[j + 1]):
        j += 1
    return j


def _snippet(words: list[W], start: int, stop: int, limit: int = 8, tail: bool = False) -> str:
    chosen = words[max(start, stop - limit):stop] if tail else words[start:min(stop, start + limit)]
    text = " ".join(w.text for w in chosen)
    if tail and stop - start > limit:
        return "… " + text
    if not tail and stop - start > limit:
        return text + " …"
    return text


def propose_cut(cards: CardsFile) -> Cut | None:
    """The in and out points around the lead claim, with reasons. None without words or cards."""

    card = lead_card(cards)
    words = words_in(cards.transcript)
    if card is None or not words:
        return None
    span = quote_span(words, card)
    if span is None:
        return None
    q0, q1 = span
    duration = cards.video.duration_ms
    reasons: list[str] = []

    # ---- out point: the end of the claim's sentence, or of its clause in a run-on sentence.
    last = _sentence_end(words, q1)
    if words[last].end - words[q1].end > RUN_ON_MS:
        last = _clause_end(words, q1)
        reasons.append(f"out: the sentence runs on past the claim; ended at the clause \"{_snippet(words, q0, last + 1, tail=True)}\"")
        why = "the end of the claim's clause"
    else:
        why = "the end of the claim's sentence"
    kept = False
    # A claim that says "no solo ..." is waiting for its "sino": keep that clause.
    claim_text = " ".join(_bare(w.text) for w in words[q0:last + 1])
    while last + 1 < len(words):
        connector = _starts_with_qualifier(words, last + 1)
        open_pair = re.search(r"\bno s[oó]lo\b", claim_text) and not re.search(r"\bsino\b", claim_text)
        if not connector and not open_pair:
            break
        if words[last + 1].speaker != words[last].speaker or words[last + 1].start - words[last].end >= SENTENCE_PAUSE_MS * 2:
            break
        nxt = _clause_end(words, last + 1)
        reason = f"\"{connector}\" qualifies the claim" if connector else "the claim says \"no solo\" and waits for its \"sino\""
        reasons.append(f"out: kept the next clause \"{_snippet(words, last + 1, nxt + 1)}\": {reason}; check that the video "
                       "reads right with it, and the full quote goes in the export caption")
        last, kept = nxt, True
        claim_text = " ".join(_bare(w.text) for w in words[q0:last + 1])
    out_ms = words[last].end + POST_ROLL_MS
    if last + 1 < len(words):
        out_ms = min(out_ms, words[last + 1].start - HANDLE_MS)
    out_ms = max(words[last].end, min(out_ms, duration))
    dropped_after = _snippet(words, last + 1, len(words)) if last + 1 < len(words) else ""
    reasons.insert(0, f"out at {out_ms / 1000:.2f} s: {why} (\"{_snippet(words, q0, last + 1, tail=True)}\")"
                   + (f"; cut after it: \"{dropped_after}\"" if dropped_after else "; the clip ends there"))

    # ---- in point: the start of the sentence (or a clause in it) that leads into the claim.
    sentence = q0
    while sentence > 0 and not _sentence_break(words[sentence - 1], words[sentence]):
        sentence -= 1
    # A clause inside the quote may open the video too, but not past the claim's own clause
    # (its subject and time frame included): "Pese a lo que dicen los críticos," can go,
    # "durante nuestra gestión" cannot, unless the verdict would land past VERDICT_HARD_MS.
    core = _core_start(words, q0, q1, cards)
    claim_start = _claim_clause_start(words, sentence, core)
    latest = core
    while latest > claim_start and not _clause_break(words[latest - 1], words[latest]):
        latest -= 1

    def starts(first: int, last: int) -> list[int]:
        return [i for i in range(first, last + 1) if i == sentence or i == claim_start or _clause_break(words[i - 1], words[i])]

    def in_for(index: int) -> int:
        start = words[index].start - PRE_ROLL_MS
        if index > 0:
            start = max(start, words[index - 1].end + GAP_GUARD_MS)
        return max(0, min(start, words[index].start))

    verdict_ms = out_ms + round(4 * 1000 / FPS)

    def lands(index: int) -> float:
        return (verdict_ms - in_for(index)) / 1000

    soft = VERDICT_RANGE_MS[1]
    outer = starts(sentence, claim_start)  # never inside the claim's clause
    chosen = next((i for i in outer if verdict_ms - in_for(i) <= soft), claim_start)
    into_clause = False
    if verdict_ms - in_for(chosen) > VERDICT_HARD_MS:
        inner = [i for i in starts(claim_start, latest) if i > claim_start]
        if inner:
            chosen = next((i for i in inner if verdict_ms - in_for(i) <= soft), inner[-1])
            into_clause = True
    in_ms = in_for(chosen)
    lead_in = "the sentence" if chosen == sentence else ("the claim's clause" if chosen == claim_start else "the clause")
    dropped_before = _snippet(words, 0, chosen, tail=True) if chosen > 0 else ""
    why_in = f"in at {in_ms / 1000:.2f} s: the start of {lead_in} that leads into the claim (\"{_snippet(words, chosen, q1 + 1)}\")"
    if dropped_before:
        why_in += f"; cut before it: \"{dropped_before}\""
    reasons.insert(0, why_in)
    if chosen > q0 and not into_clause:
        reasons.append(f"in: starts inside the quote, after its lead-in \"{_snippet(words, q0, chosen, tail=True)}\"; "
                       "the export caption keeps the full quote")
    if chosen != sentence and not into_clause:
        reasons.append(f"in: starting at the sentence (\"{_snippet(words, sentence, q0 + 1)}\") would put the verdict at "
                       f"{lands(sentence):.1f} s, past the {soft / 1000:.0f} s soft target; move in_ms to {in_for(sentence)} "
                       "to keep it")
    if into_clause:
        reasons.append(f"in: CUT INTO THE CLAIM'S CLAUSE: from its start (\"{_snippet(words, claim_start, min(q1 + 1, core + 4))}\") the "
                       f"verdict would land at {lands(claim_start):.1f} s, past about {VERDICT_HARD_MS / 1000:.0f} s, so the "
                       f"video starts at \"{_snippet(words, chosen, q1 + 1, limit=5)}\" and drops "
                       f"\"{_snippet(words, claim_start, chosen)}\"; check the subject and the time frame still read, or "
                       f"move in_ms to {in_for(claim_start)}")
    elif chosen == claim_start and lands(chosen) * 1000 > soft:
        reasons.append(f"in: kept the claim's clause with its subject and time frame (\"{_snippet(words, claim_start, min(q1 + 1, core + 4))}\"): "
                       f"the verdict lands at {lands(chosen):.1f} s, a little past the {VERDICT_RANGE_MS[0] / 1000:.0f}-"
                       f"{soft / 1000:.0f} s range, rather than starting mid-clause")
    if lands(chosen) * 1000 > VERDICT_HARD_MS:
        reasons.append(f"the verdict lands at about {lands(chosen):.1f} s even from the claim's core, "
                       f"past the {soft / 1000:.0f} s target")
    if chosen == 0 and words[0].start < 200 and words[0].text[:1].islower():
        reasons.append("the clip itself may start mid-sentence (the first word is lowercase at 0 s): check the opening words")
    return Cut(in_ms=in_ms, out_ms=out_ms, card=card.id, kept_clause=kept, reasons=reasons,
               dropped_before=dropped_before, dropped_after=dropped_after)


# ---------------------------------------------------------------- the cut's clock


@dataclass(frozen=True)
class CutFrames:
    in_frame: int  # first source frame played
    speech_end: int  # frame (on the cut's clock) where source sound stops: the out point
    available: int  # source frames from the in point to the end of the clip
    in_ms: int
    out_ms: int
    enabled: bool


def cut_frames(cards: CardsFile, fps: int = FPS) -> CutFrames:
    total = max(1, round(cards.video.duration_ms * fps / 1000))
    cut = cards.cut
    if cut is None or not cut.enabled:
        return CutFrames(0, total, total, 0, cards.video.duration_ms, False)
    in_frame = min(total - 1, round(cut.in_ms * fps / 1000))
    out_ms = min(cut.out_ms, cards.video.duration_ms)
    end = min(total, math.ceil(out_ms * fps / 1000 - 1e-9))
    return CutFrames(in_frame, max(1, end - in_frame), total - in_frame, cut.in_ms, out_ms, True)


def cut_view(cards: CardsFile, fps: int = FPS) -> tuple[CardsFile, CutFrames]:
    """The cards file on the cut's clock: times shifted to the in point, speech after the
    out point removed (it is muted), cards outside the cut left out of the video."""

    frames = cut_frames(cards, fps)
    if not frames.enabled:
        return cards, frames
    shift = frames.in_frame * 1000 / fps
    stop = frames.in_frame * 1000 / fps + frames.speech_end * 1000 / fps

    def at(ms: float) -> int:
        return max(0, round(ms - shift))

    turns = []
    for turn in cards.transcript:
        kept = [w for w in turn.words if w.start_ms >= shift - 1 and w.start_ms < stop]
        if not kept:
            continue
        words = [w.model_copy(update={"start_ms": at(w.start_ms), "end_ms": max(at(w.start_ms), at(min(w.end_ms, stop)))})
                 for w in kept]
        turns.append(turn.model_copy(update={
            "start_ms": words[0].start_ms, "end_ms": max(w.end_ms for w in words),
            "text": " ".join(w.text for w in kept), "words": words, "gold": None,
        }))
    shifted = []
    for card in cards.cards:
        inside = card.end_ms > shift + 200 and card.start_ms < stop  # it overlaps what is heard
        update = {"start_ms": at(card.start_ms), "end_ms": max(at(card.start_ms) + 400, at(card.end_ms))}
        if not inside:
            update["include"] = False
        shifted.append(card.model_copy(update=update))
    video = cards.video.model_copy(update={"duration_ms": max(1, round(cards.video.duration_ms - shift))})
    editorial = cards.editorial
    if editorial.cover_ms is not None:
        editorial = editorial.model_copy(update={"cover_ms": at(editorial.cover_ms)})
    view = cards.model_copy(update={"transcript": turns, "cards": shifted, "video": video, "editorial": editorial, "cut": None})
    return view, frames


def outside_cut(cards: CardsFile) -> list[Card]:
    """Included cards the cut leaves out of the video."""

    frames = cut_frames(cards)
    if not frames.enabled:
        return []
    start = frames.in_frame * 1000 / FPS
    stop = start + frames.speech_end * 1000 / FPS
    return [card for card in cards.included() if not (card.end_ms > start + 200 and card.start_ms < stop)]
