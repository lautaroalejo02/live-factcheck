"""Fixture-backed providers. They exercise the same pipeline as live adapters."""

from pydantic import BaseModel, Field

from live_factcheck.protocol import SourceLink
from live_factcheck.providers.base import (
    ClaimRewriter,
    ContradictionJudge,
    ContradictionRequest,
    ContradictionResult,
    EscalationRequest,
    Escalator,
    FactCheckRequest,
    FactCheckResult,
    FactChecker,
    FallacyHit,
    RewriteRequest,
    TriageDecision,
    TriageProvider,
    TriageRequest,
)


class FactGold(BaseModel):
    standalone_claim: str
    fast_verdict: str
    fast_confidence: float
    fast_explanation: str
    escalated_verdict: str | None = None
    escalated_confidence: float | None = None
    escalated_explanation: str | None = None
    sources: list[SourceLink] = Field(default_factory=list)
    contradicts: list[str] = Field(default_factory=list)


class UtteranceGold(BaseModel):
    contains_verifiable_claim: bool = False
    numerical_or_temporal: bool = False
    noise: bool = False
    noise_reason: str = "none"
    is_question: bool = False
    clarity: str | None = None
    clarity_confidence: float = 0
    fallacies: list[FallacyHit] = Field(default_factory=list)
    factcheck: FactGold | None = None


class MockTriageProvider(TriageProvider):
    def __init__(self, gold: dict[str, UtteranceGold]) -> None:
        self.gold = gold

    async def triage(self, request: TriageRequest) -> TriageDecision:
        item = self.gold.get(request.utterance_id)
        if item is None:
            return TriageDecision.neutral()
        return TriageDecision(
            contains_verifiable_claim=item.contains_verifiable_claim,
            numerical_or_temporal=item.numerical_or_temporal,
            noise=item.noise,
            noise_reason=item.noise_reason,  # type: ignore[arg-type]
            is_question=item.is_question,
            clarity=item.clarity,  # type: ignore[arg-type]
            clarity_confidence=item.clarity_confidence,
            fallacies=list(item.fallacies),
        )


class MockRewriter(ClaimRewriter):
    def __init__(self, gold: dict[str, UtteranceGold]) -> None:
        self.gold = gold

    async def rewrite(self, request: RewriteRequest) -> str:
        item = self.gold.get(request.utterance_id)
        if item and item.factcheck:
            return item.factcheck.standalone_claim
        return request.text


class MockFactChecker(FactChecker):
    def __init__(self, gold: dict[str, UtteranceGold]) -> None:
        self.gold = gold
        self.calls = 0

    async def check(self, request: FactCheckRequest) -> FactCheckResult:
        self.calls += 1
        item = self.gold.get(request.utterance_id)
        if item is None or item.factcheck is None:
            return FactCheckResult(verdict="uncertain", confidence=0.0, explanation="No replay verdict.", escalated=False)
        fact = item.factcheck
        return FactCheckResult(
            verdict=fact.fast_verdict,  # type: ignore[arg-type]
            confidence=fact.fast_confidence,
            explanation=fact.fast_explanation,
            sources=list(fact.sources),
            escalated=False,
        )


class MockEscalator(Escalator):
    def __init__(self, gold: dict[str, UtteranceGold]) -> None:
        self.gold = gold
        self.calls = 0

    async def escalate(self, request: EscalationRequest) -> FactCheckResult:
        self.calls += 1
        item = self.gold.get(request.utterance_id)
        fact = item.factcheck if item else None
        if fact and fact.escalated_verdict and fact.escalated_confidence is not None:
            return FactCheckResult(
                verdict=fact.escalated_verdict,  # type: ignore[arg-type]
                confidence=fact.escalated_confidence,
                explanation=fact.escalated_explanation or fact.fast_explanation,
                sources=list(fact.sources),
                escalated=True,
            )
        return request.fast.model_copy(update={"escalated": True})


class MockContradictionJudge(ContradictionJudge):
    def __init__(self, gold: dict[str, UtteranceGold]) -> None:
        self.gold = gold

    async def judge(self, request: ContradictionRequest) -> ContradictionResult:
        from live_factcheck.normalize import normalize_claim

        item = self.gold.get(request.new_utterance_id)
        targets = set()
        if item and item.factcheck:
            targets = {normalize_claim(claim) for claim in item.factcheck.contradicts}
        if normalize_claim(request.prior_normalized_claim) in targets:
            return ContradictionResult(
                contradicts=True,
                confidence=0.86,
                explanation="Estas afirmaciones le asignan valores incompatibles a la misma magnitud.",
            )
        return ContradictionResult(contradicts=False, confidence=0.15, explanation="No contradiction in the fixture.")
