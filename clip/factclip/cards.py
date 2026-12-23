"""`cards.json`: the human checkpoint between analyze and render.

Analyze writes it, a person edits it, render reads it and never calls an API.
The schema is strict (unknown keys are an error) so a typo such as `verdcit`
fails loudly instead of being ignored. See `clip/README.md` for the field list.

Render only draws cards with `include: true`. It refuses to run while an
included card has `reviewed: false` or has no source, unless it is told to make a
draft, which burns "BORRADOR · SIN REVISIÓN" into every frame (and shows "Falta la
fuente" in place of an unsourced verdict).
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

# The words burned into the video ("Al dato", design/TIKTOK-V2.md). The wire values stay
# the same four; only the on-screen vocabulary is local fact-check usage.
VERDICT_WORDS: dict[str, str] = {
    "refuted": "FALSO",
    "misleading": "ENGAÑOSO",
    "supported": "VERDADERO",
    "uncertain": "NO SE PUEDE SABER",
}
# What a reviewer may put in `label` for each verdict. EXAGERADO is a narrower reading of
# "misleading" that the enum cannot express; it is never derived from figures or from an
# external rating, only chosen by a person. The verdict's shape and color do not change.
ALLOWED_LABELS: dict[str, tuple[str, ...]] = {
    "refuted": ("FALSO",),
    "misleading": ("ENGAÑOSO", "EXAGERADO"),
    "supported": ("VERDADERO",),
    "uncertain": ("NO SE PUEDE SABER",),
}

QUOTE_SOFT_LIMIT = 140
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


class PrimarySource(_Strict):
    """Who produced the decisive fact (analyze's primary-source step, `providers/primary_source.py`).

    `name` is the institution ("INDEC"); empty means none could be identified and the source
    line credits the intermediary honestly ("Según Chequeado"). `url` and a found `document`
    come only from a search result on the institution's own domain, never from a model.
    `verified` is true only when that page's snippet showed the decisive `figure`; otherwise
    the attribution rests on the intermediaries in `Card.intermediaries`. A reviewer who
    opened the primary document may fill or correct any field and set `verified`.
    """

    name: str = ""
    document: str = ""
    program: str = ""  # short product label for the source line ("EPH")
    period: str = ""  # as the evidence states it ("tercer trimestre de 2025")
    period_short: str = ""  # for the source line ("3er trim. 2025")
    figure: str = ""
    url: str = ""
    verified: bool = False
    date: str = ""
    after_statement: bool = False  # the primary page is dated after the statement
    method: str = ""  # model | rules | none | reviewer
    searched: bool = False  # the primary-domain search ran
    notes: list[str] = Field(default_factory=list)

    def status(self) -> str:
        if not self.name.strip():
            return "none"
        if self.verified:
            return "verified"
        return "primary link, figure not confirmed" if self.url else "cited via intermediary"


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


class Point(_Strict):
    """One labelled value of a before/after comparison ("3.er trim. 2023": 5,7)."""

    period: str  # at the evidence's precision ("3.er trim. 2023", "junio 2026", "2024")
    value: float = Field(allow_inf_nan=False)


class BeforeAfter(_Strict):
    """Two values of the same measure at two periods, from the evidence (amendment A4).

    Used when the claim has no spoken figure to compare ("no aumentó el desempleo"): the
    screen shows "3.er trim. 2023: 5,7 %" and "3.er trim. 2025: 6,6 %" side by side, so the
    periods cannot be misread. `source` names the evidence (one of the card's sources or its
    primary source); `label` names the measure for the caption ("desempleo")."""

    before: Point
    after: Point
    unit: str = ""
    label: str = ""
    source: str = ""
    # Analyze's account, for the reviewer (render does not read them). `needs_confirmation` is
    # true when the evidence dated one of the two values differently in different snippets;
    # a final render is refused until a person checks the primary document and sets it false.
    needs_confirmation: bool = False
    baseline: str = ""  # which baseline was used and why
    alternatives: list[str] = Field(default_factory=list)  # the conflicting (value, period) readings
    method: str = ""  # model | rules | reviewer

    def problem(self) -> str | None:
        if not self.before.period.strip() or not self.after.period.strip():
            return "needs a period on both values"
        if self.before.period.strip() == self.after.period.strip():
            return "the two periods are the same"
        if not self.source.strip():
            return "needs a `source`"
        return None


class EvidenceSnippet(_Strict):
    """One search result the verdict was judged on (or the primary-domain follow-up found), as
    analyze saw it. The before/after candidates are read from these; render ignores them."""

    n: int = Field(ge=1)  # its number in the rendered evidence ("[2]"); follow-ups continue the count
    title: str = ""
    url: str = ""
    date: str = ""
    text: str = ""
    origin: Literal["verdict", "followup"] = "verdict"


class ContextBeat(_Strict):
    """An optional line after the fact that answers the obvious comeback or gives later data.

    Always labelled ("DESPUÉS: 8,3 % (3.er trim. 2026)") and never the basis of the verdict.
    Empty `text` turns it off."""

    label: Literal["DESPUÉS", "ANTES", "CONTEXTO"] = "DESPUÉS"
    text: str = ""

    @field_validator("label", mode="before")
    @classmethod
    def _label(cls, value: object) -> object:
        return " ".join(str(value).split()).upper() if isinstance(value, str) else value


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
    # Who produced the decisive fact, and who reported it (analyze's primary-source step).
    # None: the step did not run (an older file); the source line then names sources[0].
    primary_source: PrimarySource | None = None
    intermediaries: list[Source] = Field(default_factory=list)
    # Optional, reviewed copy for the motion design. Empty means a template default.
    topic: str = ""
    compare: Compare | None = None
    # A before/after comparison of the same measure at two periods (no spoken figure needed).
    # When drawable it wins over `compare` and the prose fact.
    before_after: BeforeAfter | None = None
    # Optional labelled line after the fact (later data, the obvious comeback). Off when empty.
    context_beat: ContextBeat | None = None
    # The on-screen verdict word, from ALLOWED_LABELS[verdict]. Empty uses VERDICT_WORDS.
    label: str = ""
    # Period on the source line ("Fuente: INDEC · junio 2026"). Empty uses compare.period.
    period: str = ""
    # Shown instead of the topic when the finding is deferred past other speech, so the
    # viewer knows which statement it answers ("800 casas en junio"). Empty uses the topic.
    excerpt: str = ""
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
    # The snippets of the evidence (see EvidenceSnippet) and the comparison the rules chose
    # for the fact: said_vs_data (a spoken figure), before_after (a change without one), single.
    evidence: list[EvidenceSnippet] = Field(default_factory=list)
    fact_variant: str = ""

    @model_validator(mode="after")
    def _check(self) -> "Card":
        if self.end_ms - self.start_ms < MIN_CARD_MS:
            raise ValueError(f"card {self.id}: end_ms must be at least {MIN_CARD_MS} ms after start_ms")
        if not self.quote.strip():
            raise ValueError(f"card {self.id}: quote is empty")
        if not self.explanation.strip():
            raise ValueError(f"card {self.id}: explanation is empty")
        if self.label:
            label = " ".join(self.label.split()).upper()
            if label not in ALLOWED_LABELS[self.verdict]:
                allowed = ", ".join(ALLOWED_LABELS[self.verdict])
                raise ValueError(f"card {self.id}: label {self.label!r} is not allowed for {self.verdict} (allowed: {allowed})")
            self.label = label
        return self

    @property
    def word(self) -> str:
        """The verdict word on screen."""

        return self.label or VERDICT_WORDS[self.verdict]


class Cut(_Strict):
    """The part of the source the video plays (amendment A1), on the source clock.

    Analyze proposes it from word timings and pauses: it starts at the beginning of the
    sentence or clause that leads into the lead claim and ends at the end of the claim's
    clause (or sentence, when the next clause qualifies it). A person may move `in_ms` and
    `out_ms`; render plays source speech only inside [in_ms, out_ms). After `out_ms` the
    picture may keep running under the verdict, muted, so no fragment is heard.
    `method` is `auto` until a person edits it (then `reviewer`); `enabled: false` plays the
    whole clip as before."""

    enabled: bool = True
    in_ms: int = Field(ge=0)
    out_ms: int = Field(gt=0)
    method: str = "auto"
    card: str = ""  # the lead card the cut was built around
    kept_clause: bool = False  # the out point keeps a following clause; flagged in review
    reasons: list[str] = Field(default_factory=list)  # why these points, for the reviewer
    dropped_before: str = ""  # the words cut before in_ms (the end of them), for review
    dropped_after: str = ""  # the words cut after out_ms (the start of them), for review

    @model_validator(mode="after")
    def _check(self) -> "Cut":
        if self.out_ms - self.in_ms < 1000:
            raise ValueError("cut: out_ms must be at least 1 s after in_ms")
        return self


class VideoInfo(_Strict):
    path: str = ""
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    duration_ms: int = Field(gt=0)


class Editorial(_Strict):
    """Clip-level copy and edit choices. Empty strings fall back to templates
    computed from the reviewed cards (see `factclip.editorial`)."""

    series: str = ""  # extra label under the identity strip (e.g. "EJEMPLO FICTICIO"); empty: none
    # The discreet series mark at the start of the identity strip and on the final card.
    series_mark: str = "AL DATO"
    hook: bool = True
    # Opening style (amendment A3): `claim` shows the attributed claim ("MILEI: «No aumentó el
    # desempleo»"), `question` a positive question ("¿Es cierto que no aumentó el desempleo?").
    hook_style: Literal["claim", "question"] = "claim"
    # The claim headline, a tight verbatim-based line from the lead quote (shortened, never
    # changed in meaning or polarity). Written by the video-copy step; empty: a template.
    headline: str = ""
    hook_kicker: str = ""  # version 2 only; the identity strip replaced it (kept so files load)
    hook_question: str = ""
    # Cover frame on the source clock; empty: near the end of the lead quote.
    cover_ms: int | None = Field(default=None, ge=0)
    # Longest frozen frame with silence under it, mid-video (seconds). The fact beats after
    # the claim play over the muted source instead; a source that ends too early is held
    # under the final card. Raise it only on purpose.
    max_still_s: float = Field(default=0.9, ge=0, le=30)
    # Not drawn by the "Al dato" design (the last sourced fact is the end card, and the
    # design avoids engagement prompts). Kept so files written for version 1 still load.
    cta: str = ""
    freeze: bool = True  # false: never insert a still; findings wait for a long enough gap or the tail
    punch: bool = True  # version 1 only; ignored
    # Pacing (seconds). Each finding's evidence stays up for max(3 s, read_min_s, evidence
    # words x read_s_per_word). When the inserted stills would add more than max_overrun_s
    # to the clip, the reading times above the floor are cut by one factor, never below
    # read_floor_s (and never below 3 s); review warns when that is still too long.
    read_min_s: float = Field(default=2.5, ge=0.5, le=30)
    read_s_per_word: float = Field(default=0.4, ge=0, le=5)
    max_overrun_s: float = Field(default=15.0, ge=0, le=600)
    read_floor_s: float = Field(default=3.0, ge=0.5, le=30)


class Framing(_Strict):
    """How the source fills the vertical frame. The tool cannot detect faces: a person
    sets where the speaker's eyes are, as fractions of the source width and height.

    `fill` (default) crops the source to cover 1080x1920 and puts the eyes at (500, 552).
    `fit` keeps more of a wide shot: a sharper copy at most 1320 px high over a blurred,
    dimmed copy. `contain` shows the whole shot at 1080 px wide over the blurred copy.
    """

    mode: Literal["fill", "fit", "contain"] = "fill"
    focus_x: float = Field(default=0.5, ge=0, le=1)
    focus_y: float = Field(default=0.30, ge=0, le=1)
    # Extra crop (1 = none) around the eye point, e.g. 1.15 to push a broadcaster logo in a
    # corner out of the frame. It softens the picture by the same factor.
    zoom: float = Field(default=1.0, ge=1.0, le=2.0)
    # Slow punch-ins on the same shot, driven by the timeline (deterministic). false: none.
    punch_in: bool = True


class ClipContext(_Strict):
    """Who is speaking and when, as the person running analyze confirmed it (--speaker etc.).

    Besides the hook kicker, it goes to claim extraction, the evidence judge and the
    escalation step (`statement_context()`), so "nuestra gestión" or "el año pasado" become
    an explicit subject and date before anything is searched.
    """

    speaker: str = ""
    speaker_short: str = ""  # the name on the identity strip ("MILEI"); empty: the last word of `speaker`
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
    framing: Framing = Field(default_factory=Framing)
    warnings: list[str] = Field(default_factory=list)
    reference: Reference | None = None
    cut: Cut | None = None

    @model_validator(mode="after")
    def _check(self) -> "CardsFile":
        ids = [card.id for card in self.cards]
        duplicates = sorted({card_id for card_id in ids if ids.count(card_id) > 1})
        if duplicates:
            raise ValueError(f"duplicate card ids: {', '.join(duplicates)}")
        for card in self.cards:
            if card.start_ms >= self.video.duration_ms:
                raise ValueError(f"card {card.id}: start_ms is past the end of the video")
        if self.cut is not None and self.cut.in_ms >= self.video.duration_ms:
            raise ValueError("cut: in_ms is past the end of the video")
        return self

    def included(self) -> list[Card]:
        return sorted((card for card in self.cards if card.include), key=lambda card: (card.start_ms, card.id))

    def unreviewed(self) -> list[Card]:
        return [card for card in self.included() if not card.reviewed]

    def unsourced(self) -> list[Card]:
        return [card for card in self.included() if not card.sources]


def advisories(cards: CardsFile) -> list[str]:
    """Things a reviewer should look at. Not errors: render still runs."""

    notes: list[str] = []
    included = cards.included()
    for card in included:
        if len(card.quote) > QUOTE_SOFT_LIMIT and cards.cut is None:
            # With a cut the screen shows the claim headline and the heard words; the full quote
            # belongs in the caption. Without one, a long quote means a long clip.
            notes.append(f"{card.id}: quote is {len(card.quote)} characters; trim it to the words that matter")
        if not card.sources:
            notes.append(f"{card.id}: no sources; a final render is refused (a draft shows \"Falta la fuente\")")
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
        suggestion = label_suggestion(card)
        if suggestion:
            notes.append(suggestion)
    if cards.reference and not cards.reference.matched_card:
        notes.append(
            f"no card matches {cards.reference.publisher}'s checked statement; check the clip contains it "
            "(or the pipeline missed it)"
        )
    for card in included:
        notes.extend(primary_source_advisories(card))
    for card in included:
        ba = card.before_after
        if ba is not None and ba.needs_confirmation:
            notes.append(f"{card.id}: CONFIRM the before/after periods (a final render is refused until "
                         f"before_after.needs_confirmation is false): {' | '.join(ba.alternatives)}")
    for card in included:
        for flag in card.period_flags:
            notes.append(f"{card.id}: period not confirmed: {flag}")
    for left, right in zip(included, included[1:]):
        if right.start_ms < left.end_ms:
            notes.append(f"{left.id} and {right.id} overlap in time; the later card waits for the earlier one's reading time")
    notes.extend(motion_advisories(cards))
    return notes


def primary_source_advisories(card: Card) -> list[str]:
    """Attributions a reviewer should confirm by opening the primary document."""

    primary = card.primary_source
    if primary is None:
        return []
    via = ", ".join(source.name for source in card.intermediaries) or "an intermediary"
    if not primary.name.strip():
        return [f"{card.id}: no producer of the data identified; the source line credits {via} (\"Según ...\")"]
    notes: list[str] = []
    if not primary.verified:
        if primary.url:
            notes.append(
                f"{card.id}: UNVERIFIED attribution to {primary.name}: its page matches the period but its snippet does "
                f"not show the figure; open {primary.url} and set primary_source.verified if it does"
            )
        else:
            notes.append(
                f"{card.id}: UNVERIFIED attribution to {primary.name}: cited via {via} only; no {primary.name} document "
                "confirmed the figure. Find it, or keep the line knowing it rests on the intermediary"
            )
    if primary.after_statement:
        notes.append(f"{card.id}: the {primary.name} document is dated {primary.date}, after the statement: later context only")
    return notes


def label_suggestion(card: Card) -> str | None:
    """A reviewer hint when an external rating names an allowed label the card does not use.

    Never applied: the reviewer sets `label` only if they agree with that reading."""

    ext = card.external
    if ext is None:
        return None
    wanted = " ".join(ext.label.split()).upper()
    if wanted in ALLOWED_LABELS[card.verdict] and wanted != card.word:
        return (
            f"{card.id}: {ext.publisher} rated this {ext.label!r}; the video says {card.word}. "
            f"Set \"label\": \"{wanted}\" only if you agree with that reading"
        )
    return None


def motion_advisories(cards: CardsFile) -> list[str]:
    """Checks for the optional motion-design fields (topic, compare, editorial) and the copy limits."""

    from factclip.editorial import compare_source_ok, copy_problems, hook_problem

    notes: list[str] = []
    for card in cards.included():
        if card.compare is not None:
            problem = card.compare.problem()
            if problem:
                notes.append(f"{card.id}: compare {problem}; the card shows its explanation instead of figures")
            elif card.sources and not compare_source_ok(card):
                notes.append(f"{card.id}: compare.source is not one of the card's sources; the card shows its explanation")
        if not card.topic.strip():
            notes.append(f"{card.id}: no topic; the subject line uses the shortened claim")
    problem = hook_problem(cards)
    if problem:
        notes.append(problem)
    notes.extend(copy_problems(cards))
    return notes


def load_cards(path: str | Path) -> CardsFile:
    return CardsFile.model_validate_json(Path(path).read_text(encoding="utf-8"))


def save_cards(cards: CardsFile, path: str | Path) -> None:
    Path(path).write_text(pretty_json(cards.model_dump(mode="json", exclude_none=True)) + "\n", encoding="utf-8")
