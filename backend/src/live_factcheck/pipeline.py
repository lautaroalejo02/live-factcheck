"""Turn ASR events into transcript deltas and alert cards."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass

from live_factcheck.buffer import RollingSpeakerBuffer, Utterance
from live_factcheck.config import Settings
from live_factcheck.fixtures import Fixture, FixtureMerge, FixtureUtterance, gold_index
from live_factcheck.guards import quote_verbatim, should_escalate
from live_factcheck.ledger import CachedVerdict, Ledger, StoredClaim
from live_factcheck.normalize import normalize_claim
from live_factcheck.protocol import (
    AlertCard,
    ErrorMessage,
    ServerMessage,
    SpeakerMergeEntry,
    SpeakersMerged,
    SpeakersRenamed,
    TranscriptDelta,
)
from live_factcheck.providers.base import (
    ClaimRewriter,
    ContradictionJudge,
    ContradictionRequest,
    EmbeddingProvider,
    EscalationRequest,
    Escalator,
    FactCheckRequest,
    FactCheckResult,
    FactChecker,
    ProviderNotConfigured,
    ProviderUnavailable,
    RewriteRequest,
    TriageDecision,
    TriageProvider,
    TriageRequest,
)
from live_factcheck.providers.embeddings import HashingEmbedder
from live_factcheck.providers.mock import (
    MockContradictionJudge,
    MockEscalator,
    MockFactChecker,
    MockRewriter,
    MockTriageProvider,
)
from live_factcheck.taxonomy import RETRIEVAL_MIN_COSINE, RETRIEVAL_TOP_K

logger = logging.getLogger(__name__)

# Lanes degrade on any provider failure. The three known types carry a message
# written for the viewer. Anything else is a bug in an adapter: it is logged and
# reported by type only, and the turn keeps its transcript.
_LANE_ERRORS = (Exception,)
_KNOWN_LANE_ERRORS = (ProviderNotConfigured, ProviderUnavailable, NotImplementedError)


@dataclass
class LaneServices:
    triage: TriageProvider
    rewriter: ClaimRewriter
    factchecker: FactChecker
    escalator: Escalator
    embedder: EmbeddingProvider
    judge: ContradictionJudge


def services_for_fixture(fixture: Fixture) -> LaneServices:
    gold = gold_index(fixture)
    return LaneServices(
        triage=MockTriageProvider(gold),
        rewriter=MockRewriter(gold),
        factchecker=MockFactChecker(gold),
        escalator=MockEscalator(gold),
        embedder=HashingEmbedder(),
        judge=MockContradictionJudge(gold),
    )


class Pipeline:
    def __init__(self, settings: Settings, ledger: Ledger) -> None:
        self.settings = settings
        self.ledger = ledger
        self.buffer = RollingSpeakerBuffer(window_ms=settings.rolling_window_ms)
        self.emitted_pairs: set[tuple[str, str]] = set()
        self.degraded: set[str] = set()

    async def iter_fixture(
        self,
        session_id: str,
        fixture: Fixture,
        services: LaneServices,
        *,
        pace: str = "instant",
    ) -> AsyncIterator[ServerMessage]:
        last_ms = 0
        for event in fixture.events:
            if pace == "realtime" and isinstance(event, FixtureUtterance):
                delay_s = max(0, event.start_ms - last_ms) / 1000
                last_ms = event.start_ms
                if delay_s:
                    await asyncio.sleep(delay_s)
            if isinstance(event, FixtureUtterance):
                batch = await self.consume_utterance(session_id, event, services)
            elif isinstance(event, FixtureMerge):
                batch = await self.consume_merge(session_id, event, services)
            else:
                batch = []
            for message in batch:
                yield message

    async def consume_utterance(
        self,
        session_id: str,
        event: FixtureUtterance,
        services: LaneServices,
    ) -> list[ServerMessage]:
        messages: list[ServerMessage] = []
        utterance = self.buffer.add(
            Utterance(
                utterance_id=event.utterance_id,
                speaker_id=event.speaker_id,
                speaker_label=event.speaker_label,
                start_ms=event.start_ms,
                end_ms=event.end_ms,
                text=event.text,
                is_final=event.is_final,
            )
        )
        messages.append(
            TranscriptDelta(
                session_id=session_id,
                utterance_id=utterance.utterance_id,
                speaker_id=utterance.speaker_id,
                speaker_label=utterance.speaker_label,
                start_ms=utterance.start_ms,
                end_ms=utterance.end_ms,
                text=utterance.text,
                is_final=utterance.is_final,
                revision=1,
            )
        )
        if not utterance.is_final:
            return messages

        prior = self.buffer.last_question(utterance.start_ms)
        decision = await self._triage(session_id, utterance, prior, services, messages)
        utterance.is_question = decision.is_question
        if decision.noise:
            return messages

        self._rhetoric(session_id, utterance, prior, decision, messages)
        if decision.contains_verifiable_claim and not decision.is_question and not utterance.text.rstrip().endswith("?"):
            await self._fact_and_contradiction(session_id, utterance, decision, services, messages)
        return messages

    async def consume_merge(
        self,
        session_id: str,
        event: FixtureMerge,
        services: LaneServices,
    ) -> list[ServerMessage]:
        affected = self.buffer.merge(event.from_speaker_id, event.to_speaker_id, event.to_speaker_label)
        moved = self.ledger.merge_speaker(session_id, event.from_speaker_id, event.to_speaker_id)
        messages: list[ServerMessage] = [
            SpeakersMerged(
                session_id=session_id,
                merges=[
                    SpeakerMergeEntry(
                        from_speaker_id=event.from_speaker_id,
                        to_speaker_id=self.buffer.resolve(event.to_speaker_id),
                        to_speaker_label=event.to_speaker_label,
                    )
                ],
                affected_utterance_ids=affected,
            )
        ]
        for claim_id in moved:
            claim = self.ledger.get_claim(claim_id)
            if claim is None:
                continue
            await self._contradictions(
                session_id,
                claim,
                services,
                messages,
                speaker_label=event.to_speaker_label or self._label(claim.speaker_id),
            )
        return messages

    def apply_names(self, session_id: str, names: dict[str, str]) -> SpeakersRenamed:
        for utterance in self.buffer.utterances:
            canonical = self.buffer.resolve(utterance.speaker_id)
            if canonical in names:
                utterance.speaker_label = names[canonical]
            elif utterance.speaker_id in names:
                utterance.speaker_label = names[utterance.speaker_id]
        return SpeakersRenamed(session_id=session_id, names=names)

    async def _triage(
        self,
        session_id: str,
        utterance: Utterance,
        prior: Utterance | None,
        services: LaneServices,
        messages: list[ServerMessage],
    ) -> TriageDecision:
        request = TriageRequest(
            utterance_id=utterance.utterance_id,
            speaker_id=utterance.speaker_id,
            speaker_label=utterance.speaker_label,
            text=utterance.text,
            window_text=self.buffer.render_window(utterance.speaker_id, utterance.end_ms, prior),
            prior_question=prior.text if prior else None,
        )
        try:
            return await services.triage.triage(request)
        except _LANE_ERRORS as exc:
            self._degrade(session_id, "triage", exc, messages)
            return TriageDecision.neutral()

    def _rhetoric(
        self,
        session_id: str,
        utterance: Utterance,
        prior: Utterance | None,
        decision: TriageDecision,
        messages: list[ServerMessage],
    ) -> None:
        if (
            prior is not None
            and decision.clarity in {"non_reply", "ambiguous"}
            and not decision.is_question
        ):
            threshold = (
                self.settings.ambiguous_min_confidence
                if decision.clarity == "ambiguous"
                else self.settings.rhetoric_min_confidence
            )
            if decision.clarity_confidence >= threshold and quote_verbatim(utterance.text, utterance.text):
                messages.append(
                    self._card(
                        session_id=session_id,
                        lane="rhetoric",
                        kind="dodged_question",
                        utterance=utterance,
                        quote=utterance.text,
                        label=decision.clarity or "non_reply",
                        verdict=decision.clarity or "non_reply",
                        confidence=decision.clarity_confidence,
                        explanation=f"No responde la pregunta: {prior.text}",
                    )
                )
        for fallacy in decision.fallacies:
            if fallacy.confidence < self.settings.rhetoric_min_confidence:
                continue
            quote = fallacy.quote.strip() or utterance.text
            if not quote_verbatim(quote, utterance.text):
                continue
            messages.append(
                self._card(
                    session_id=session_id,
                    lane="rhetoric",
                    kind="fallacy",
                    utterance=utterance,
                    quote=quote,
                    label=fallacy.label,
                    verdict=fallacy.label,
                    confidence=fallacy.confidence,
                    explanation=f"Falacia marcada: {fallacy.label.replace('_', ' ')}.",
                )
            )

    async def _fact_and_contradiction(
        self,
        session_id: str,
        utterance: Utterance,
        decision: TriageDecision,
        services: LaneServices,
        messages: list[ServerMessage],
    ) -> None:
        started = time.perf_counter()
        standalone = utterance.text
        try:
            rewritten = await services.rewriter.rewrite(
                RewriteRequest(
                    utterance_id=utterance.utterance_id,
                    text=utterance.text,
                    window_text=self.buffer.render_window(utterance.speaker_id, utterance.end_ms, None),
                )
            )
            if rewritten.strip():
                standalone = rewritten.strip()
        except _LANE_ERRORS as exc:
            self._degrade(session_id, "rewrite", exc, messages)

        normalized = normalize_claim(standalone)
        if not normalized:
            return
        cached = self.ledger.get_cached(normalized)
        result: FactCheckResult | None
        if cached is not None:
            result = FactCheckResult(
                verdict=cached.verdict,  # type: ignore[arg-type]
                confidence=cached.confidence,
                explanation=cached.explanation,
                sources=cached.sources,
                escalated=cached.escalated,
            )
        else:
            result = await self._check(session_id, utterance, standalone, decision, services, messages)
            if result is not None:
                self.ledger.put_cache(
                    CachedVerdict(
                        normalized_claim=normalized,
                        verdict=result.verdict,
                        confidence=result.confidence,
                        explanation=result.explanation,
                        sources=result.sources,
                        escalated=result.escalated,
                    )
                )

        quote = utterance.text
        if decision.claim_span and quote_verbatim(decision.claim_span, utterance.text):
            quote = decision.claim_span
        if result is not None and result.confidence >= self.settings.factcheck_min_confidence:
            messages.append(
                self._card(
                    session_id=session_id,
                    lane="fact_check",
                    kind="fact_check",
                    utterance=utterance,
                    quote=quote,
                    label=result.verdict,
                    verdict=result.verdict,
                    confidence=result.confidence,
                    explanation=result.explanation,
                    sources=result.sources,
                    escalated=result.escalated,
                    standalone_claim=standalone,
                    latency_ms=max(0, int((time.perf_counter() - started) * 1000)),
                )
            )

        embedding = await services.embedder.embed(normalized)
        claim = StoredClaim(
            claim_id=f"{session_id}:{utterance.utterance_id}",
            session_id=session_id,
            speaker_id=utterance.speaker_id,
            normalized_claim=normalized,
            verbatim_quote=quote,
            start_ms=utterance.start_ms,
            end_ms=utterance.end_ms,
            utterance_id=utterance.utterance_id,
            embedding=embedding,
        )
        self.ledger.add_claim(claim)
        stored = self.ledger.get_claim(claim.claim_id)
        if stored is not None:
            await self._contradictions(session_id, stored, services, messages, speaker_label=utterance.speaker_label)

    async def _check(
        self,
        session_id: str,
        utterance: Utterance,
        standalone: str,
        decision: TriageDecision,
        services: LaneServices,
        messages: list[ServerMessage],
    ) -> FactCheckResult | None:
        try:
            fast = await services.factchecker.check(
                FactCheckRequest(
                    utterance_id=utterance.utterance_id,
                    claim=standalone,
                    numerical_or_temporal=decision.numerical_or_temporal,
                )
            )
        except _LANE_ERRORS as exc:
            self._degrade(session_id, "factcheck", exc, messages)
            return None
        if not should_escalate(
            numerical_or_temporal=decision.numerical_or_temporal,
            verdict=fast.verdict,
            confidence=fast.confidence,
        ):
            return fast
        try:
            reviewed = await services.escalator.escalate(
                EscalationRequest(
                    utterance_id=utterance.utterance_id,
                    claim=standalone,
                    fast=fast,
                    numerical_or_temporal=decision.numerical_or_temporal,
                )
            )
        except _LANE_ERRORS as exc:
            self._degrade(session_id, "escalation", exc, messages)
            if fast.verdict == "supported":
                return None
            return fast
        return reviewed.model_copy(update={"escalated": True})

    async def _contradictions(
        self,
        session_id: str,
        claim: StoredClaim,
        services: LaneServices,
        messages: list[ServerMessage],
        *,
        speaker_label: str,
    ) -> None:
        try:
            neighbors = self.ledger.nearest(
                session_id,
                claim.speaker_id,
                claim.embedding,
                exclude_claim_id=claim.claim_id,
                limit=RETRIEVAL_TOP_K,
                min_cosine=RETRIEVAL_MIN_COSINE,
            )
        except _LANE_ERRORS as exc:
            self._degrade(session_id, "embedding", exc, messages)
            return
        for _score, prior in neighbors:
            if prior.normalized_claim == claim.normalized_claim:
                continue
            pair = _pair(claim.claim_id, prior.claim_id)
            if pair in self.emitted_pairs:
                continue
            try:
                judged = await services.judge.judge(
                    ContradictionRequest(
                        new_utterance_id=claim.utterance_id,
                        new_claim=claim.normalized_claim,
                        new_quote=claim.verbatim_quote,
                        prior_claim_id=prior.claim_id,
                        prior_normalized_claim=prior.normalized_claim,
                        prior_quote=prior.verbatim_quote,
                    )
                )
            except _LANE_ERRORS as exc:
                self._degrade(session_id, "contradiction", exc, messages)
                return
            if not judged.contradicts or judged.confidence < self.settings.contradiction_min_confidence:
                continue
            transcript = self.buffer.transcript_text()
            if not quote_verbatim(claim.verbatim_quote, transcript):
                continue
            if not quote_verbatim(prior.verbatim_quote, transcript):
                continue
            self.emitted_pairs.add(pair)
            messages.append(
                AlertCard(
                    session_id=session_id,
                    alert_id=_alert_id(),
                    lane="contradiction",
                    kind="possible_contradiction",
                    speaker_id=self.ledger.resolve_speaker(session_id, claim.speaker_id),
                    speaker_label=speaker_label,
                    utterance_id=claim.utterance_id,
                    quote=claim.verbatim_quote,
                    start_ms=claim.start_ms,
                    end_ms=claim.end_ms,
                    label="possible_contradiction",
                    verdict="possible_contradiction",
                    confidence=judged.confidence,
                    explanation=judged.explanation,
                    related_quote=prior.verbatim_quote,
                    related_start_ms=prior.start_ms,
                    related_end_ms=prior.end_ms,
                    related_speaker_id=prior.speaker_id,
                    related_utterance_id=prior.utterance_id,
                )
            )
            return

    def _degrade(self, session_id: str, lane: str, exc: BaseException, messages: list[ServerMessage]) -> None:
        if not isinstance(exc, _KNOWN_LANE_ERRORS):
            logger.error("%s lane raised an unexpected error", lane, exc_info=exc)
        if lane in self.degraded:
            return
        self.degraded.add(lane)
        messages.append(
            ErrorMessage(
                session_id=session_id,
                code=_error_code(exc),
                message=(
                    str(exc)
                    if isinstance(exc, _KNOWN_LANE_ERRORS)
                    else f"{lane} lane failed with an unexpected {type(exc).__name__}. See the backend log."
                ),
            )
        )

    def _label(self, speaker_id: str) -> str:
        canonical = self.buffer.resolve(speaker_id)
        for utterance in reversed(self.buffer.utterances):
            if utterance.speaker_id == canonical:
                return utterance.speaker_label
        return canonical

    def _card(
        self,
        *,
        session_id: str,
        lane: str,
        kind: str,
        utterance: Utterance,
        quote: str,
        label: str,
        verdict: str,
        confidence: float,
        explanation: str,
        sources: list | None = None,
        escalated: bool = False,
        standalone_claim: str | None = None,
        latency_ms: int | None = None,
    ) -> AlertCard:
        return AlertCard(
            session_id=session_id,
            alert_id=_alert_id(),
            lane=lane,  # type: ignore[arg-type]
            kind=kind,  # type: ignore[arg-type]
            speaker_id=utterance.speaker_id,
            speaker_label=utterance.speaker_label,
            utterance_id=utterance.utterance_id,
            quote=quote,
            start_ms=utterance.start_ms,
            end_ms=utterance.end_ms,
            label=label,
            verdict=verdict,
            confidence=confidence,
            explanation=explanation,
            sources=sources or [],
            escalated=escalated,
            standalone_claim=standalone_claim,
            latency_ms=latency_ms,
        )


def _error_code(exc: BaseException) -> str:
    if isinstance(exc, ProviderNotConfigured):
        return "provider_not_configured"
    if isinstance(exc, NotImplementedError):
        return "provider_not_implemented"
    return "provider_unavailable"


def _alert_id() -> str:
    return f"alert_{uuid.uuid4().hex[:12]}"


def _pair(left: str, right: str) -> tuple[str, str]:
    return (left, right) if left < right else (right, left)
