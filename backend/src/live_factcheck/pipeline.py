"""Turn ASR events into transcript deltas and alert cards."""

from __future__ import annotations

import asyncio
import logging
import time
import uuid
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field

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
    ClaimItem,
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
from live_factcheck.providers.embeddings import HashingEmbedder, embedding_space
from live_factcheck.providers.mock import (
    MockContradictionJudge,
    MockEscalator,
    MockFactChecker,
    MockRewriter,
    MockTriageProvider,
)
from live_factcheck.statement_context import StatementContext, usable
from live_factcheck.taxonomy import RETRIEVAL_TOP_K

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


Sink = Callable[[ServerMessage], None]


@dataclass
class FactJob:
    """What the slow fact-check phase needs from the serial phase.

    `utterance` is the buffer's own object, so a speaker merge that lands while the
    job is in flight is visible through it. `window_text` is snapshotted by the serial
    phase so the rewrite sees the context as of the turn, not as of whenever the job runs.
    `started` is taken when the turn becomes a job, so `latency_ms` includes queueing.
    """

    session_id: str
    utterance: Utterance
    decision: TriageDecision
    window_text: str
    started: float = field(default_factory=time.perf_counter)


@dataclass(frozen=True)
class SelectedClaim:
    """One claim of a turn that will be fact-checked: its card quote and its rewrite."""

    quote: str
    standalone_claim: str
    normalized: str


def select_claims(
    items: list[ClaimItem],
    turn_text: str,
    *,
    claim_span: str | None,
    max_claims: int,
) -> list[SelectedClaim]:
    """Apply the quote guard, dedupe, and the cap to a rewriter's claim list.

    An item is kept only if its quote passes `quote_verbatim` against the turn and its
    rewrite normalizes to something new for this turn. If no item survives (plain-text
    rewrite, invalid JSON, every quote paraphrased, empty list), the turn falls back to
    the single-claim behavior: the first usable rewrite or else the raw turn, quoted by
    the triage span when it is verbatim and by the whole turn otherwise.
    """

    cap = max(1, max_claims)
    selected: list[SelectedClaim] = []
    seen: set[str] = set()
    for item in items:
        if len(selected) >= cap:
            break
        if item.quote is None or not quote_verbatim(item.quote, turn_text):
            continue
        normalized = normalize_claim(item.standalone_claim)
        if not normalized or normalized in seen:
            continue
        seen.add(normalized)
        selected.append(SelectedClaim(item.quote.strip(), item.standalone_claim.strip(), normalized))
    if selected:
        return selected

    standalone = next((item.standalone_claim.strip() for item in items if item.standalone_claim.strip()), "")
    standalone = standalone or turn_text
    normalized = normalize_claim(standalone)
    if not normalized:
        return []
    quote = claim_span if claim_span and quote_verbatim(claim_span, turn_text) else turn_text
    return [SelectedClaim(quote, standalone, normalized)]


@dataclass
class TurnStart:
    """Result of the serial phase: frames to send now, and the slow work to schedule."""

    messages: list[ServerMessage]
    fact: FactJob | None = None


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
    def __init__(self, settings: Settings, ledger: Ledger, context: StatementContext | None = None) -> None:
        self.settings = settings
        self.ledger = ledger
        # Optional speaker context (who, when, where). The offline clip tool passes it; the
        # live socket can set the same object later without a protocol change. None keeps
        # every request exactly as it was without the feature.
        self.context: StatementContext | None = usable(context)
        self.buffer = RollingSpeakerBuffer(window_ms=settings.rolling_window_ms)
        self.emitted_pairs: set[tuple[str, str]] = set()
        self.degraded: set[str] = set()
        # Live concurrency (see ARCHITECTURE.md, "Live concurrency model"). Every ledger
        # call and every buffer read or write below is synchronous, so on the event loop
        # a block with no `await` in it is atomic. The slow awaits sit between those
        # blocks. These two sets cover what has to stay claimed across an await:
        #   _inflight: normalized claim -> future of the one check paying for it.
        #   _pairs_judging: claim pairs a judge call is already deciding.
        self._inflight: dict[str, asyncio.Future[FactCheckResult | None]] = {}
        self._pairs_judging: set[tuple[str, str]] = set()
        # Bounds per-claim checks across all turns. The session's own slots bound turns;
        # one multi-claim turn fans out here, so the number of searches and escalations
        # in flight stays at `factcheck_concurrency` however many claims a turn holds.
        # A claim never waits for a turn slot, so the two cannot deadlock.
        self._claim_slots = asyncio.Semaphore(max(1, settings.factcheck_concurrency))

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
        """Replay path: both phases back to back, one list of frames in the original order."""

        turn = await self.begin_utterance(session_id, event, services)
        if turn.fact is not None:
            await self.run_fact_check(turn.fact, services, turn.messages.append, concurrent=False)
        return turn.messages

    async def begin_utterance(
        self,
        session_id: str,
        event: FixtureUtterance,
        services: LaneServices,
    ) -> TurnStart:
        """Serial phase: buffer, transcript delta, triage, rhetoric cards.

        Must run one turn at a time in arrival order (it appends to the rolling buffer
        and triage reads the question context). Returns the slow work as a `FactJob`
        instead of running it.
        """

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
            return TurnStart(messages)

        prior = self.buffer.last_question(utterance.start_ms)
        decision = await self._triage(session_id, utterance, prior, services, messages.append)
        utterance.is_question = decision.is_question
        if decision.noise:
            return TurnStart(messages)

        self._rhetoric(session_id, utterance, prior, decision, messages.append)
        if decision.contains_verifiable_claim and not decision.is_question and not utterance.text.rstrip().endswith("?"):
            job = FactJob(
                session_id=session_id,
                utterance=utterance,
                decision=decision,
                window_text=self.buffer.render_window(utterance.speaker_id, utterance.end_ms, None),
            )
            return TurnStart(messages, job)
        return TurnStart(messages)

    async def consume_merge(
        self,
        session_id: str,
        event: FixtureMerge,
        services: LaneServices,
    ) -> list[ServerMessage]:
        messages, moved = self.apply_merge(session_id, event)
        await self.recheck_merged(session_id, event, moved, services, messages.append)
        return messages

    def apply_merge(self, session_id: str, event: FixtureMerge) -> tuple[list[ServerMessage], list[str]]:
        """Serial, synchronous half of a merge: rewrite the buffer and the ledger.

        Returns the `speakers.merged` frame and the ids of stored claims that changed
        speaker. Everything here runs without an await, so no fact-check job can observe
        the buffer and the ledger half-merged. A job that is still in flight stores its
        claim later through `Ledger.add_claim`, which resolves aliases, so it lands under
        the canonical speaker without any help from this method.
        """

        affected = self.buffer.merge(event.from_speaker_id, event.to_speaker_id, event.to_speaker_label)
        moved = self.ledger.merge_speaker(session_id, event.from_speaker_id, event.to_speaker_id)
        message = SpeakersMerged(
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
        return [message], moved

    async def recheck_merged(
        self,
        session_id: str,
        event: FixtureMerge,
        moved: list[str],
        services: LaneServices,
        out: Sink,
    ) -> None:
        """Slow half of a merge: look for contradictions among the claims that changed speaker.

        Safe to run later, and concurrently with turns. Claims are re-read and neighbors
        are searched when this runs, so it sees claims that finished after the merge;
        a claim that finishes after its own search ran is covered by that claim's own
        search, which finds the moved claims under the canonical id.
        """

        for claim_id in moved:
            claim = self.ledger.get_claim(claim_id)
            if claim is None:
                continue
            await self._contradictions(
                session_id,
                claim,
                services,
                out,
                speaker_label=lambda claim=claim: event.to_speaker_label or self._label(claim.speaker_id),
            )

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
        out: Sink,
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
            self._degrade(session_id, "triage", exc, out)
            return TriageDecision.neutral()

    def _rhetoric(
        self,
        session_id: str,
        utterance: Utterance,
        prior: Utterance | None,
        decision: TriageDecision,
        out: Sink,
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
                out(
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
            out(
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

    async def run_fact_check(
        self,
        job: FactJob,
        services: LaneServices,
        out: Sink,
        *,
        concurrent: bool = True,
    ) -> None:
        """Slow phase: claim extraction, then one fact-check per claim.

        One rewriter call returns up to `max_claims_per_turn` claims (see `select_claims`).
        Each claim then runs `_run_claim` on its own: cache, search and escalation, fact
        card, claim store, contradiction. Live mode runs the claims of a turn at the same
        time, bounded by `_claim_slots`; replay (`concurrent=False`) runs them in order so
        the frames are deterministic.
        """

        session_id, utterance, decision = job.session_id, job.utterance, job.decision
        cap = max(1, self.settings.max_claims_per_turn)
        items: list[ClaimItem] = []
        try:
            items = await services.rewriter.extract(
                RewriteRequest(
                    utterance_id=utterance.utterance_id,
                    text=utterance.text,
                    window_text=job.window_text,
                    max_claims=cap,
                    context=self.context,
                )
            )
        except _LANE_ERRORS as exc:
            self._degrade(session_id, "rewrite", exc, out)

        claims = select_claims(items, utterance.text, claim_span=decision.claim_span, max_claims=cap)
        if not concurrent or len(claims) <= 1:
            for index, claim in enumerate(claims):
                await self._run_claim(job, index, claim, services, out)
            return
        results = await asyncio.gather(
            *(self._run_claim(job, index, claim, services, out) for index, claim in enumerate(claims)),
            return_exceptions=True,
        )
        # Siblings ran to the end; an unexpected error in one is still reported by the caller.
        for result in results:
            if isinstance(result, BaseException):
                raise result

    async def _run_claim(
        self,
        job: FactJob,
        index: int,
        selected: SelectedClaim,
        services: LaneServices,
        out: Sink,
    ) -> None:
        """One claim: verdict, fact card, claim store, contradiction search.

        Safe to run for several claims and turns at once. Each frame goes to `out` as
        soon as it is ready, so the fact card does not wait for the contradiction search.
        Each `await` is a point where another claim may run, so the steps that need to be
        atomic are kept free of awaits (cache lookup + in-flight claim, claim store +
        neighbor retrieval).
        """

        session_id, utterance, decision = job.session_id, job.utterance, job.decision
        async with self._claim_slots:
            normalized, standalone, quote = selected.normalized, selected.standalone_claim, selected.quote
            result = await self._verdict(session_id, utterance, normalized, standalone, decision, services, out)

            if result is not None and result.confidence >= self.settings.factcheck_min_confidence:
                out(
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
                        latency_ms=max(0, int((time.perf_counter() - job.started) * 1000)),
                    )
                )

            try:
                # The standalone sentence, not the ledger key: `normalize_claim` drops accents
                # and ñ, which a semantic model reads. The hashing embedder normalizes it itself.
                embedding = await services.embedder.embed(standalone)
            except _KNOWN_LANE_ERRORS as exc:
                # A vendor failure: the fact card is already out, and without a vector the
                # claim cannot be compared, so it is not stored. An adapter bug still propagates.
                self._degrade(session_id, "embedding", exc, out)
                return
            # No await from here to `nearest`: the claim is stored and its neighbors are read
            # in one step. Of two claims that finish together, the second to store sees the
            # first, so the pair is searched at least once. `add_claim` resolves speaker
            # aliases, so a merge that landed while this job ran puts the claim under the
            # canonical id; one that lands later moves the stored row. The first claim of a
            # turn keeps the historical id `session:utterance`; later ones add `#n`.
            suffix = "" if index == 0 else f"#{index + 1}"
            claim = StoredClaim(
                claim_id=f"{session_id}:{utterance.utterance_id}{suffix}",
                session_id=session_id,
                speaker_id=utterance.speaker_id,
                normalized_claim=normalized,
                verbatim_quote=quote,
                start_ms=utterance.start_ms,
                end_ms=utterance.end_ms,
                utterance_id=utterance.utterance_id,
                embedding=embedding,
                embedding_space=embedding_space(services.embedder),
            )
            self.ledger.add_claim(claim)
            stored = self.ledger.get_claim(claim.claim_id)
            if stored is not None:
                await self._contradictions(
                    session_id, stored, services, out, speaker_label=lambda: utterance.speaker_label
                )

    async def _verdict(
        self,
        session_id: str,
        utterance: Utterance,
        normalized: str,
        standalone: str,
        decision: TriageDecision,
        services: LaneServices,
        out: Sink,
    ) -> FactCheckResult | None:
        """Cache, then an identical claim already in flight, then a real check.

        The cache lookup and the in-flight registration have no await between them, so
        two identical claims cannot both miss and both start a search. The check's owner
        writes the cache and then resolves the future in one step, so a claim arriving
        at any moment finds either the future or the cached row.
        """

        # With a statement date the verdict depends on it, so the cache key carries it. Without
        # a context the key is the normalized claim, as before.
        key = normalized if self.context is None or not self.context.date else f"{normalized} @{self.context.date}"
        cached = self.ledger.get_cached(key)
        if cached is not None and self.settings.factcheck_escalate_all and not cached.escalated:
            cached = None  # an unreviewed fast verdict is not good enough in escalate-all mode
        if cached is not None:
            return FactCheckResult(
                verdict=cached.verdict,  # type: ignore[arg-type]
                confidence=cached.confidence,
                explanation=cached.explanation,
                sources=cached.sources,
                escalated=cached.escalated,
            )
        pending = self._inflight.get(key)
        if pending is not None:
            # shield: cancelling this waiter must not cancel the owner's future.
            return await asyncio.shield(pending)

        future: asyncio.Future[FactCheckResult | None] = asyncio.get_running_loop().create_future()
        self._inflight[key] = future
        result: FactCheckResult | None = None
        try:
            result = await self._check(session_id, utterance, standalone, decision, services, out)
            if result is not None:
                self.ledger.put_cache(
                    CachedVerdict(
                        normalized_claim=key,
                        verdict=result.verdict,
                        confidence=result.confidence,
                        explanation=result.explanation,
                        sources=result.sources,
                        escalated=result.escalated,
                    )
                )
        finally:
            # Also on cancel or error: waiters get what there is (None if the check died).
            del self._inflight[key]
            future.set_result(result)
        return result

    async def _check(
        self,
        session_id: str,
        utterance: Utterance,
        standalone: str,
        decision: TriageDecision,
        services: LaneServices,
        out: Sink,
    ) -> FactCheckResult | None:
        try:
            fast = await services.factchecker.check(
                FactCheckRequest(
                    utterance_id=utterance.utterance_id,
                    claim=standalone,
                    numerical_or_temporal=decision.numerical_or_temporal,
                    context=self.context,
                )
            )
        except _LANE_ERRORS as exc:
            self._degrade(session_id, "factcheck", exc, out)
            return None
        if not self.settings.factcheck_escalate_all and not should_escalate(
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
                    context=self.context,
                )
            )
        except _LANE_ERRORS as exc:
            self._degrade(session_id, "escalation", exc, out)
            if fast.verdict == "supported":
                return None
            return fast
        return reviewed.model_copy(update={"escalated": True})

    async def _contradictions(
        self,
        session_id: str,
        claim: StoredClaim,
        services: LaneServices,
        out: Sink,
        *,
        speaker_label: Callable[[], str],
    ) -> None:
        try:
            # Only vectors from the claim's own embedding space are ranked against it.
            neighbors = self.ledger.nearest_in_space(
                session_id,
                claim.speaker_id,
                claim.embedding,
                claim.embedding_space,
                exclude_claim_id=claim.claim_id,
                limit=RETRIEVAL_TOP_K,
                min_cosine=services.embedder.min_cosine,
            )
        except _LANE_ERRORS as exc:
            self._degrade(session_id, "embedding", exc, out)
            return
        for _score, prior in neighbors:
            if prior.normalized_claim == claim.normalized_claim:
                continue
            # Claims split from one turn share its words and are near each other by
            # construction. A speaker contradicting themselves inside one sentence is
            # not what this lane is for, and judging every sibling pair would cost a
            # judge call per pair on every multi-claim turn.
            if prior.utterance_id == claim.utterance_id:
                continue
            pair = _pair(claim.claim_id, prior.claim_id)
            # Another job may be judging this very pair (a claim that finished while a
            # merge recheck ran). Skip it rather than pay twice and card twice.
            if pair in self.emitted_pairs or pair in self._pairs_judging:
                continue
            self._pairs_judging.add(pair)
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
                self._degrade(session_id, "contradiction", exc, out)
                return
            finally:
                self._pairs_judging.discard(pair)
            # No await below: the verdict, the pair record and the card are one step.
            if not judged.contradicts or judged.confidence < self.settings.contradiction_min_confidence:
                continue
            transcript = self.buffer.transcript_text()
            if not quote_verbatim(claim.verbatim_quote, transcript):
                continue
            if not quote_verbatim(prior.verbatim_quote, transcript):
                continue
            self.emitted_pairs.add(pair)
            out(
                AlertCard(
                    session_id=session_id,
                    alert_id=_alert_id(),
                    lane="contradiction",
                    kind="possible_contradiction",
                    speaker_id=self.ledger.resolve_speaker(session_id, claim.speaker_id),
                    speaker_label=speaker_label(),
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

    def _degrade(self, session_id: str, lane: str, exc: BaseException, out: Sink) -> None:
        if not isinstance(exc, _KNOWN_LANE_ERRORS):
            logger.error("%s lane raised an unexpected error", lane, exc_info=exc)
        if lane in self.degraded:
            return
        self.degraded.add(lane)
        out(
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
