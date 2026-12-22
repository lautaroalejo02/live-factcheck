"""`cards.json`: the human checkpoint between analyze and render.

Analyze writes it, a person edits it, render reads it and never calls an API.
The schema is strict (unknown keys are an error) so a typo such as `verdcit`
fails loudly instead of being ignored. See `clip/README.md` for the field list.

Render only draws cards with `include: true`. It refuses to run while an
included card has `reviewed: false`, unless it is told to make a draft, which
burns "BORRADOR · SIN REVISIÓN" into every frame.
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from live_factcheck.statement_context import StatementContext

from factclip.jsonfmt import pretty_json
from factclip.transcript import Turn

CARDS_FORMAT = "factclip-cards@1"

Verdict = Literal["refuted", "misleading", "supported", "uncertain"]

# Burned into the video. Same words as the extension's badges (sidepanel/copy.ts).
VERDICT_LABELS: dict[str, str] = {
    "refuted": "Refutado",
    "misleading": "Engañoso",
    "supported": "Respaldado",
    "uncertain": "Incierto",
}

# Above these lengths text still renders (the scene shrinks the type), but it is
# hard to read on a phone in the few seconds a card is on screen.
QUOTE_SOFT_LIMIT = 140
EXPLANATION_SOFT_LIMIT = 150
MIN_CARD_MS = 400

# Short names for the sources the fact lane ranks first (providers/source_priority.py).
KNOWN_SOURCE_NAMES: dict[str, str] = {
    "indec.gob.ar": "INDEC",
    "bcra.gob.ar": "BCRA",
    "argentina.gob.ar": "Argentina.gob.ar",
    "casarosada.gob.ar": "Casa Rosada",
    "boletinoficial.gob.ar": "Boletín Oficial",
    "datos.gob.ar": "datos.gob.ar",
    "hcdn.gob.ar": "Diputados",
    "diputados.gob.ar": "Diputados",
    "senado.gob.ar": "Senado",
    "csjn.gov.ar": "Corte Suprema",
    "economia.gob.ar": "Ministerio de Economía",
    "worldbank.org": "Banco Mundial",
    "bancomundial.org": "Banco Mundial",
    "imf.org": "FMI",
    "cepal.org": "CEPAL",
    "oecd.org": "OCDE",
    "un.org": "ONU",
    "chequeado.com": "Chequeado",
    "factual.afp.com": "AFP Factual",
    "latamchequea.com": "LatamChequea",
}


def source_name(url: str, title: str = "") -> str:
    """A short publisher name for a URL: a known name, else the bare host."""

    host = (urlsplit(url).hostname or "").lower().rstrip(".")
    best = ""
    for domain in KNOWN_SOURCE_NAMES:
        if (host == domain or host.endswith("." + domain)) and len(domain) > len(best):
            best = domain
    if best:
        return KNOWN_SOURCE_NAMES[best]
    if host:
        return host.removeprefix("www.")
    return title.strip()[:40] or "fuente sin nombre"


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Source(_Strict):
    name: str
    url: str = ""
    title: str = ""

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("source name is empty")
        return value.strip()


class ExternalRating(_Strict):
    """A published fact-checker's rating of the same statement (from the queue). Never drives the verdict."""

    publisher: str = "Chequeado"
    label: str  # as published, e.g. "Falso", "Exagerado"
    verdict: Verdict | None = None  # what the label maps to (factclip/queue.py RATING_MAP)
    clean: bool = False  # false when the two scales do not line up one to one
    url: str = ""


class Reference(_Strict):
    """The queue item this clip was made for. Written by analyze with --item."""

    publisher: str = "Chequeado"
    item_id: str
    queue_path: str = ""
    url: str
    title: str = ""
    statement: str = ""
    speaker: str = ""
    rating_label: str = ""
    rating_verdict: Verdict | None = None
    rating_clean: bool = False
    published_at: str = ""
    matched_card: str = ""  # card id whose quote matches the statement, "" if none
    trim: dict[str, int] = Field(default_factory=dict)  # start_ms/end_ms cut from the original video


class Compare(_Strict):
    """Reviewed figures for the comparison bars (optional, written by a person).

    `said` is the figure in the quote, `data` what the evidence says, both in the
    same `unit`, geography and `period`. `source` names the evidence. Render draws
    the bars only when `drawable()`; otherwise the card shows its explanation.
    """

    said: float | None = Field(default=None, allow_inf_nan=False)
    data: float | None = Field(default=None, allow_inf_nan=False)
    unit: str = ""
    period: str = ""
    source: str = ""
    data_label: str = ""

    def problem(self) -> str | None:
        """Why the bars cannot be drawn, or None when they can."""

        if self.said is None or self.data is None:
            return "needs both `said` and `data`"
        if not self.unit.strip():
            return "needs a `unit`"
        if not self.source.strip():
            return "needs a `source`"
        if self.said < 0 or self.data < 0:
            return "negative values are explained in text, not drawn as bars"
        if max(self.said, self.data) == 0:
            return "both values are zero"
        return None

    def drawable(self) -> bool:
        return self.problem() is None


class Card(_Strict):
    id: str
    include: bool = True
    reviewed: bool = False
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    speaker_id: str = "speaker_0"
    quote: str
    claim: str = ""
    verdict: Verdict
    explanation: str  # the on-screen copy (analyze's video-copy step writes a short one)
    sources: list[Source] = Field(default_factory=list)
    # Optional, reviewed copy for the motion design. Empty means a template default.
    topic: str = ""
    compare: Compare | None = None
    # Informational: what the pipeline produced. Render does not read these.
    pipeline_explanation: str = ""  # the fact-check's full explanation, for the reviewer
    copy_note: str = ""  # how the on-screen explanation/topic/compare were written
    selection: str = ""  # why analyze included or dropped the card
    confidence: float | None = Field(default=None, ge=0, le=1)
    escalated: bool | None = None
    utterance_id: str = ""
    note: str = ""
    external: ExternalRating | None = None
    # Period check (informational). `evidence_dates` are the dates the search gave the
    # sources the verdict was judged on; `period_flags` say why the evidence's period could
    # not be confirmed against the statement date (see `factclip.period`). Render ignores both.
    evidence_dates: list[str] = Field(default_factory=list)
    period_flags: list[str] = Field(default_factory=list)

    @model_validator(mode="after")
    def _check(self) -> "Card":
        if self.end_ms - self.start_ms < MIN_CARD_MS:
            raise ValueError(f"card {self.id}: end_ms must be at least {MIN_CARD_MS} ms after start_ms")
        if not self.quote.strip():
            raise ValueError(f"card {self.id}: quote is empty")
        if not self.explanation.strip():
            raise ValueError(f"card {self.id}: explanation is empty")
        return self


class VideoInfo(_Strict):
    path: str = ""
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    duration_ms: int = Field(gt=0)


class Editorial(_Strict):
    """Clip-level copy and edit choices. Empty strings fall back to templates
    computed from the reviewed cards (see `factclip.editorial`)."""

    series: str = ""
    hook: bool = True
    hook_kicker: str = ""
    hook_question: str = ""
    cta: str = ""
    freeze: bool = True
    punch: bool = True
    # Pacing (seconds). Each explanation stays up for max(read_min_s, words x
    # read_s_per_word) after its stamp. When the findings would keep the last frame
    # held longer than max_overrun_s after the clip ends, every reading time is cut
    # by the same factor, never below read_floor_s. The recap comes after that.
    read_min_s: float = Field(default=2.5, ge=0.5, le=30)
    read_s_per_word: float = Field(default=0.4, ge=0, le=5)
    max_overrun_s: float = Field(default=6.0, ge=0, le=600)
    read_floor_s: float = Field(default=1.5, ge=0.5, le=30)


class ClipContext(_Strict):
    """Who is speaking and when, as the person running analyze confirmed it (--speaker etc.).

    Besides the hook kicker, it goes to claim extraction, the evidence judge and the
    escalation step (`statement_context()`), so "nuestra gestión" or "el año pasado" become
    an explicit subject and date before anything is searched.
    """

    speaker: str = ""
    speaker_role: str = ""
    date: str = ""
    event: str = ""
    country: str = ""
    term_start: str = ""  # when the speaker's term began, free text; never guessed
    note: str = ""  # free-text context, sent to the prompts as written

    def statement_context(self) -> StatementContext | None:
        """The backend's view of this context, or None when nothing was given."""

        context = StatementContext(
            speaker=self.speaker,
            role=self.speaker_role,
            date=self.date,
            event=self.event,
            country=self.country,
            term_start=self.term_start,
            note=self.note,
        )
        return None if context.is_empty() else context


class CardsFile(_Strict):
    format: Literal["factclip-cards@1"] = CARDS_FORMAT
    video: VideoInfo
    language: str = "es"
    generated_at: str = ""
    providers: dict[str, str] = Field(default_factory=dict)
    # Display names. Empty hides the name on the card; a diarization id is never shown.
    speakers: dict[str, str] = Field(default_factory=dict)
    cards: list[Card]
    transcript: list[Turn]
    editorial: Editorial = Field(default_factory=Editorial)
    context: ClipContext = Field(default_factory=ClipContext)
    warnings: list[str] = Field(default_factory=list)
    reference: Reference | None = None

    @model_validator(mode="after")
    def _check(self) -> "CardsFile":
        ids = [card.id for card in self.cards]
        duplicates = sorted({card_id for card_id in ids if ids.count(card_id) > 1})
        if duplicates:
            raise ValueError(f"duplicate card ids: {', '.join(duplicates)}")
        for card in self.cards:
            if card.start_ms >= self.video.duration_ms:
                raise ValueError(f"card {card.id}: start_ms is past the end of the video")
        return self

    def included(self) -> list[Card]:
        return sorted((card for card in self.cards if card.include), key=lambda card: (card.start_ms, card.id))

    def unreviewed(self) -> list[Card]:
        return [card for card in self.included() if not card.reviewed]


def advisories(cards: CardsFile) -> list[str]:
    """Things a reviewer should look at. Not errors: render still runs."""

    notes: list[str] = []
    included = cards.included()
    for card in included:
        if len(card.quote) > QUOTE_SOFT_LIMIT:
            notes.append(f"{card.id}: quote is {len(card.quote)} characters; trim it to the words that matter")
        if len(card.explanation) > EXPLANATION_SOFT_LIMIT:
            notes.append(f"{card.id}: explanation is {len(card.explanation)} characters; aim for under {EXPLANATION_SOFT_LIMIT}")
        if not card.sources:
            notes.append(f"{card.id}: no sources; the video will show \"Sin fuente citada\" for this card")
        if card.end_ms > cards.video.duration_ms:
            notes.append(f"{card.id}: end_ms is past the end of the video")
        transcript_text = " ".join(" ".join(turn.text.split()) for turn in cards.transcript)
        if " ".join(card.quote.split()) not in transcript_text:
            notes.append(f"{card.id}: quote is not verbatim in the transcript; check it against the audio")
    for card in included:
        if card.external is None:
            continue
        ext = card.external
        if ext.verdict is None:
            notes.append(f"{card.id}: {ext.publisher} rated this {ext.label!r}, which has no verdict equivalent; compare by hand")
        elif ext.verdict != card.verdict:
            notes.append(
                f"{card.id}: DISAGREES with {ext.publisher}: tool says {card.verdict}, {ext.publisher} says {ext.label!r} "
                f"(~{ext.verdict}); read their article before publishing"
            )
        elif not ext.clean:
            notes.append(f"{card.id}: {ext.publisher}'s {ext.label!r} only roughly matches {card.verdict}; check the nuance")
    if cards.reference and not cards.reference.matched_card:
        notes.append(
            f"no card matches {cards.reference.publisher}'s checked statement; check the clip contains it "
            "(or the pipeline missed it)"
        )
    for card in included:
        for flag in card.period_flags:
            notes.append(f"{card.id}: period not confirmed: {flag}")
    for left, right in zip(included, included[1:]):
        if right.start_ms < left.end_ms:
            notes.append(f"{left.id} and {right.id} overlap in time; the later card waits for the earlier one's reading time")
    notes.extend(motion_advisories(cards))
    return notes


def motion_advisories(cards: CardsFile) -> list[str]:
    """Checks for the optional motion-design fields (topic, compare, editorial)."""

    from factclip.editorial import hook_problem

    notes: list[str] = []
    for card in cards.included():
        if card.compare is not None:
            problem = card.compare.problem()
            if problem:
                notes.append(f"{card.id}: compare {problem}; the card shows its explanation instead of bars")
            elif card.sources and card.compare.source.strip().lower() not in {s.name.lower() for s in card.sources}:
                notes.append(f"{card.id}: compare.source is not one of the card's sources")
        if not card.topic.strip():
            notes.append(f"{card.id}: no topic; the topic strip and the recap use the shortened claim")
    problem = hook_problem(cards)
    if problem:
        notes.append(problem)
    return notes


def load_cards(path: str | Path) -> CardsFile:
    return CardsFile.model_validate_json(Path(path).read_text(encoding="utf-8"))


def save_cards(cards: CardsFile, path: str | Path) -> None:
    Path(path).write_text(pretty_json(cards.model_dump(mode="json", exclude_none=True)) + "\n", encoding="utf-8")
