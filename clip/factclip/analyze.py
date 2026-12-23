"""Stage 1: video (or transcript) in, `cards.json` out.

The turns go through the backend's real replay path, `Pipeline.iter_fixture`:
rolling buffer, triage, claim extraction with the quote guard, cache, fact-check,
escalation policy and contradiction retrieval. Only fact-check cards are kept for
the video. Every card rule of the live pipeline therefore holds here too (no fast
`supported` without escalation, verbatim quotes, the noise gate, confidence floors).

Providers:
- `mock`: the replay mocks, answering from `gold` blocks in the transcript. No key.
- `live`: `build_live_lanes(settings)`, the same lanes the live socket uses,
  configured from the environment / `.env` exactly as the backend is.
- `auto` (default): `live` when `TRIAGE_PROVIDER` is not `mock`, else `mock`.

Offline there is no latency budget, so analyze escalates every verdict
(`FACTCHECK_ESCALATE_ALL` on a copy of the settings; the live socket keeps it
off): every card gets the reasoning model's explanation, never the fast lane's
placeholder. Right after the pipeline, the primary-source step
(`attach_primary_sources`, backend `providers/primary_source.py`) names who produced
each card's decisive fact and looks for their own document; the live socket never runs
it. `prepare_for_video` then runs after the pipeline (and after a
queue item is linked): the speaker context, the card ranking
(`selection.py`), the short on-screen copy (`videocopy.py`) and the period checks
(`period.py`).

Speaker context (`ClipContext`: name, role, statement date, event, country, term start,
a free note) is optional. When given it goes to `Pipeline(context=...)`, so claim
extraction writes the subject and the date into each standalone claim and the evidence
judge and the escalation step weigh sources against the statement date. Without it the
pipeline behaves exactly as the live socket does.
"""

from __future__ import annotations

import asyncio
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from live_factcheck.config import Settings
from live_factcheck.fixtures import Fixture, FixtureUtterance
from live_factcheck.ledger import Ledger
from live_factcheck.pipeline import LaneServices, Pipeline, services_for_fixture
from live_factcheck.protocol import AlertCard, ErrorMessage
from live_factcheck.providers.local_asr import describe_file_asr, file_transcriber_for
from live_factcheck.providers.base import FactChecker, FactCheckRequest, FactCheckResult
from live_factcheck.providers.factory import build_live_lanes
from live_factcheck.providers.mock import UtteranceGold
from live_factcheck.session import services_from_lanes
from live_factcheck.statement_context import StatementContext, parse_statement_date

from live_factcheck.protocol import SourceLink
from live_factcheck.providers.primary_source import PrimarySourceResolver, institution_named, on_primary_domain, parse_evidence

from factclip.cards import Card, CardsFile, ClipContext, EvidenceSnippet, PrimarySource, Source, VideoInfo, source_name
from factclip.cut import propose_cut
from factclip.editorial import prefill_compare
from factclip.media import MediaInfo, extract_audio, probe
from factclip.period import evidence_dates, period_flags
from factclip.selection import VIDEO_MIN_CONFIDENCE, apply_context, rank_cards
from factclip.transcript import Transcript, Turn, locate_quote, transcript_from_batch
from factclip.videocopy import ChatClient, CopyReport, chat_client_for, write_video_copy


@dataclass
class AnalyzeResult:
    cards: CardsFile
    transcript: Transcript
    warnings: list[str] = field(default_factory=list)


def choose_providers(settings: Settings, mode: str) -> str:
    if mode in {"mock", "live"}:
        return mode
    return "mock" if settings.triage_provider == "mock" else "live"


def fixture_from_transcript(transcript: Transcript) -> Fixture:
    events = [
        FixtureUtterance(
            kind="utterance",
            utterance_id=turn.utterance_id,
            speaker_id=turn.speaker_id,
            speaker_label=transcript.speakers.get(turn.speaker_id) or turn.speaker_id,
            start_ms=turn.start_ms,
            end_ms=turn.end_ms,
            text=turn.text,
            is_final=True,
            gold=turn.gold or UtteranceGold(),
        )
        for turn in transcript.turns
    ]
    return Fixture(id="clip", title=transcript.source or "clip", language=transcript.language, events=events)


def services_for(transcript: Transcript, settings: Settings, providers: str) -> LaneServices:
    if providers == "mock":
        return services_for_fixture(fixture_from_transcript(transcript))
    return services_from_lanes(build_live_lanes(settings))


class RecordingFactChecker(FactChecker):
    """Passes every check through and keeps the rendered evidence of each claim, for the period checks."""

    def __init__(self, inner: FactChecker, evidence: dict[str, str]) -> None:
        self.inner = inner
        self.evidence = evidence

    async def check(self, request: FactCheckRequest) -> FactCheckResult:
        result = await self.inner.check(request)
        self.evidence[request.claim] = result.evidence
        return result


def card_from_alert(alert: AlertCard, turns: dict[str, Turn], index: int, evidence: str = "") -> Card:
    turn = turns.get(alert.utterance_id)
    start_ms, end_ms = (alert.start_ms, alert.end_ms)
    if turn is not None:
        start_ms, end_ms = locate_quote(turn, alert.quote)
    if end_ms - start_ms < 400:
        end_ms = start_ms + 400
    sources = [Source(name=source_name(link.url, link.title), url=link.url, title=link.title) for link in alert.sources]
    return Card(
        id=f"c{index}",
        include=True,
        reviewed=False,
        start_ms=start_ms,
        end_ms=end_ms,
        speaker_id=alert.speaker_id,
        quote=alert.quote,
        claim=alert.standalone_claim or "",
        verdict=alert.verdict if alert.verdict in {"refuted", "misleading", "supported", "uncertain"} else "uncertain",  # type: ignore[arg-type]
        explanation=alert.explanation,
        sources=sources,
        # Only the figure the speaker said, when it is unambiguous; the data side is for the reviewer.
        compare=prefill_compare(alert.quote),
        confidence=round(alert.confidence, 3),
        escalated=alert.escalated,
        utterance_id=alert.utterance_id,
        evidence_dates=evidence_dates(evidence),
        evidence=evidence_snippets(evidence),
    )


SNIPPET_MAX_CHARS = 1500


def evidence_snippets(evidence: str) -> list[EvidenceSnippet]:
    """The rendered evidence back as snippets, kept on the card so the before/after candidates
    can be read again from cards.json without a vendor call."""

    return [
        EvidenceSnippet(n=item.index, title=item.title, url=item.url, date=item.date,
                        text=" ".join(item.snippet.split())[:SNIPPET_MAX_CHARS])
        for item in parse_evidence(evidence)
        if item.index >= 1
    ]


async def run_pipeline(
    transcript: Transcript,
    settings: Settings,
    services: LaneServices,
    *,
    ledger_path: str = ":memory:",
    context: StatementContext | None = None,
) -> tuple[list[AlertCard], list[str]]:
    """Feed every turn through the replay path. Returns fact-check cards and lane warnings."""

    ledger = Ledger(ledger_path)
    try:
        pipeline = Pipeline(settings, ledger, context=context)
        alerts: list[AlertCard] = []
        warnings: list[str] = []
        session_id = f"clip-{uuid.uuid4().hex[:8]}"
        async for message in pipeline.iter_fixture(session_id, fixture_from_transcript(transcript), services):
            if isinstance(message, AlertCard) and message.lane == "fact_check":
                alerts.append(message)
            elif isinstance(message, ErrorMessage):
                warnings.append(f"{message.code}: {message.message}")
        return alerts, warnings
    finally:
        ledger.close()


def build_cards(
    transcript: Transcript,
    alerts: list[AlertCard],
    media: MediaInfo,
    *,
    video_path: str,
    providers: dict[str, str],
    warnings: list[str],
    evidence: dict[str, str] | None = None,
    context: ClipContext | None = None,
) -> CardsFile:
    turns = {turn.utterance_id: turn for turn in transcript.turns}
    evidence = evidence or {}
    cards = [
        card_from_alert(alert, turns, index, evidence.get(alert.standalone_claim or "", ""))
        for index, alert in enumerate(alerts, start=1)
    ]
    width, height = media.display_size
    # Gold is test data for the mock providers; it does not belong in the review file.
    clean_turns = [turn.model_copy(update={"gold": None}) for turn in transcript.turns]
    return CardsFile(
        video=VideoInfo(path=video_path, width=width, height=height, duration_ms=media.duration_ms),
        language=transcript.language,
        generated_at=datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
        providers=providers,
        speakers={turn.speaker_id: transcript.speakers.get(turn.speaker_id, "") for turn in transcript.turns},
        cards=cards,
        transcript=clean_turns,
        warnings=warnings,
        context=context or ClipContext(),
    )


async def transcribe(video: Path, settings: Settings, asr: str | None = None) -> Transcript:
    """Speech-to-text for a local file. `asr` (local | whisper | parakeet | elevenlabs) overrides FILE_ASR_PROVIDER."""

    with tempfile.TemporaryDirectory(prefix="factclip-") as tmp:
        audio = extract_audio(video, Path(tmp) / "audio.wav")
        transcriber = file_transcriber_for(settings, asr)
        batch = await transcriber.transcribe(audio)
    return transcript_from_batch(batch, source=str(video), language=settings.elevenlabs_language or "es")


def provider_summary(settings: Settings, providers: str, asr: str) -> dict[str, str]:
    if providers == "mock":
        lanes = {"lanes": "mock (gold answers from the transcript)"}
    else:
        lanes = {
            "triage": settings.triage_provider,
            "factcheck": "perplexity",
            "chat": settings.chat_provider,
            "embedding": settings.embedding_provider,
            "contradiction": settings.contradiction_provider,
        }
    return {"asr": asr, **lanes}


async def analyze(
    video: Path,
    *,
    settings: Settings,
    transcript: Transcript | None = None,
    providers: str = "auto",
    ledger_path: str = ":memory:",
    escalate_all: bool = True,
    context: ClipContext | None = None,
    primary_source: bool = True,
    resolver: PrimarySourceResolver | None = None,
    asr: str | None = None,
) -> AnalyzeResult:
    if escalate_all:
        settings = settings.model_copy(update={"factcheck_escalate_all": True})
    # Offline there is time for the primary-source step; the live socket keeps it off.
    settings = settings.model_copy(update={"primary_source_resolution": primary_source})
    media = probe(video)
    if transcript is None:
        transcript = await transcribe(video, settings, asr)
        asr_used = describe_file_asr(settings, asr)
    else:
        asr_used = f"transcript file ({transcript.source or 'given'})"
    if transcript.duration_ms is None:
        transcript = transcript.model_copy(update={"duration_ms": media.duration_ms})
    chosen = choose_providers(settings, providers)
    warnings: list[str] = []
    if chosen == "mock" and not transcript.has_gold():
        warnings.append("mock providers answer only from `gold` blocks; this transcript has none, so no card was made")
    late = [turn.utterance_id for turn in transcript.turns if turn.start_ms >= media.duration_ms]
    if late:
        warnings.append(f"turns start after the video ends: {', '.join(late)}")
    services = services_for(transcript, settings, chosen)
    evidence: dict[str, str] = {}
    services.factchecker = RecordingFactChecker(services.factchecker, evidence)
    alerts, lane_warnings = await run_pipeline(
        transcript,
        settings,
        services,
        ledger_path=ledger_path,
        context=context.statement_context() if context is not None else None,
    )
    warnings.extend(lane_warnings)
    cards = build_cards(
        transcript,
        [alert for alert in alerts if alert.start_ms < media.duration_ms],
        media,
        video_path=str(video),
        providers=provider_summary(settings, chosen, asr_used),
        warnings=warnings,
        evidence=evidence,
        context=context,
    )
    if settings.primary_source_resolution and cards.cards:
        if resolver is None:
            # Mock lanes call no vendor: rules only, no search.
            resolver = PrimarySourceResolver() if chosen == "mock" else PrimarySourceResolver.from_settings(settings)
        warnings.extend(await attach_primary_sources(cards, resolver, evidence))
        cards.providers["primary_source"] = primary_summary(resolver)
        if resolver.search is not None:
            warnings.extend(await follow_up_missing_values(cards, resolver))
    return AnalyzeResult(cards=cards, transcript=transcript, warnings=warnings)


def primary_summary(resolver: PrimarySourceResolver) -> str:
    model = getattr(resolver.completer, "name", "") if resolver.completer is not None else ""
    return (f"model {model}" if model else "rules") + (" + primary-domain search" if resolver.search is not None else ", no search")


async def attach_primary_sources(cards: CardsFile, resolver: PrimarySourceResolver, evidence: dict[str, str]) -> list[str]:
    """Mutates `cards`: `primary_source` and `intermediaries` on every card. Returns warnings.

    Runs after the verdicts, one resolution per card, concurrently. A failure leaves that
    card without the step (its source line names its first source), never loses the card."""

    statement = parse_statement_date(cards.context.date)

    async def one(card: Card) -> str | None:
        explanation = card.pipeline_explanation or card.explanation
        links = [SourceLink(title=s.title or s.name, url=s.url) for s in card.sources if s.url]
        try:
            found = await resolver.resolve(
                claim=card.claim or card.quote,
                explanation=explanation,
                evidence=evidence.get(card.claim, ""),
                sources=links,
                statement_date=statement,
            )
        except Exception as exc:  # the step is an addition; it must not lose the analysis
            return f"{card.id}: primary-source step failed ({type(exc).__name__}); the source line names the first source"
        card.primary_source = PrimarySource.model_validate(
            {**found.model_dump(exclude={"cited_via"}), "method": found.method}
        )
        card.intermediaries = [Source(name=source_name(link.url, link.title), url=link.url, title=link.title) for link in found.cited_via]
        return None

    results = await asyncio.gather(*(one(card) for card in cards.cards))
    return [warning for warning in results if warning]


async def follow_up_missing_values(cards: CardsFile, resolver: PrimarySourceResolver) -> list[str]:
    """Mutates `cards`: for a before/after card whose evidence lacks one of the two values while
    its producer is known, ONE search restricted to the producer's domains for the missing
    period's figure (`datapoints.missing_period`). Results on that domain join `card.evidence`
    as `followup` snippets; nothing else changes. Analysis time only: render never searches."""

    from factclip.datapoints import display_period, missing_period

    async def one(card: Card) -> str | None:
        wanted = missing_period(card, cards.context)
        if wanted is None or card.primary_source is None:
            return None
        period, query = wanted
        institution = institution_named(card.primary_source.name)
        if institution is None:
            return None
        try:
            found = await resolver.search_domains(query, institution)
        except Exception as exc:  # the follow-up is an addition; it must not lose the analysis
            return f"{card.id}: follow-up search for {display_period(period)} failed ({type(exc).__name__})"
        kept = [item for item in found or [] if on_primary_domain(item.url, institution, resolver.policy)]
        next_n = max((s.n for s in card.evidence), default=0) + 1
        for offset, item in enumerate(kept):
            card.evidence.append(EvidenceSnippet(n=next_n + offset, title=item.title, url=item.url, date=item.date,
                                                 text=" ".join(item.snippet.split())[:SNIPPET_MAX_CHARS], origin="followup"))
        card.primary_source.notes.append(
            f"follow-up search for the missing {display_period(period)} value ({query!r}): "
            + (f"{len(kept)} result(s) on {', '.join(institution.domains)}" if found is not None else "could not run")
        )
        return None

    results = await asyncio.gather(*(one(card) for card in cards.cards))
    return [warning for warning in results if warning]


async def prepare_for_video(
    cards: CardsFile,
    *,
    settings: Settings,
    context: ClipContext | None = None,
    max_cards: int | None = None,
    min_confidence: float = VIDEO_MIN_CONFIDENCE,
    chat: ChatClient | None | str = "auto",
) -> list[str]:
    """Mutates `cards`: context and speaker name, ranking, on-screen copy, period flags. Returns warnings.

    `context` defaults to the one analyze stored in `cards.context`. A card below
    `min_confidence` is not included by default (its `selection` says so).

    It ends by proposing the cut (`cards.cut`, see `factclip.cut`): where the video starts
    and ends around the lead claim.

    `chat="auto"` uses the configured chat provider when its key and model are set,
    except with mock lanes, where no vendor is called. Pass a client (tests use
    fakes) or None (template copy).
    """

    warnings: list[str] = []
    apply_context(cards, context or cards.context)
    included = rank_cards(cards, max_cards, min_confidence)
    dropped = len(cards.cards) - len(included)
    if dropped:
        warnings.append(f"{dropped} card(s) set to include: false by the ranking; see each card's `selection`")
    if chat == "auto":
        mock = cards.providers.get("lanes", "").startswith("mock")
        chat = None if mock else chat_client_for(settings)
    report: CopyReport = await write_video_copy(cards, chat)  # type: ignore[arg-type]
    cards.providers["video_copy"] = report.origin
    warnings.extend(report.warnings)
    warnings.extend(flag_periods(cards))
    # The in and out points around the lead claim (A1); the reviewer moves them in cards.json.
    cards.cut = propose_cut(cards)
    if cards.cut is not None and cards.cut.kept_clause:
        warnings.append("cut: the out point keeps a clause that qualifies the claim; check it in review")
    cards.warnings.extend(warnings)
    return warnings


def flag_periods(cards: CardsFile) -> list[str]:
    """Mutates `cards`: fills `period_flags` on every card. Returns clip-level warnings.

    Needs a parseable statement date to compare dates; without one it says so once and
    flags only unresolved references in the claims.
    """

    context = cards.context
    given = context.statement_context() is not None
    statement = parse_statement_date(context.date)
    for card in cards.cards:
        card.period_flags = period_flags(card, statement, term_start=context.term_start) if given else []
    if given and statement is None:
        return [
            "no statement date (--date YYYY-MM-DD): the periods of the evidence were not checked against it"
            + (f"; {context.date!r} is not a calendar date" if context.date.strip() else "")
        ]
    if not given:
        return ["no speaker context given (--speaker, --date, ...): claims were searched without whose term or which period"]
    return []


def analyze_sync(*args, **kwargs) -> AnalyzeResult:
    return asyncio.run(analyze(*args, **kwargs))
