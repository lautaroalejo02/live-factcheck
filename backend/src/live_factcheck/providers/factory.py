"""Build the live provider set from settings.

Replay does not use this factory. It builds mocks from the fixture so a test
never needs an API key.
"""

from dataclasses import dataclass

from live_factcheck.config import Settings
from live_factcheck.providers.anthropic_text import AnthropicEscalator, AnthropicRewriter
from live_factcheck.providers.openai_text import OpenAIEscalator, OpenAIRewriter
from live_factcheck.providers.base import (
    ClaimRewriter,
    ContradictionJudge,
    ContradictionRequest,
    ContradictionResult,
    EmbeddingProvider,
    Escalator,
    FactChecker,
    FactCheckRequest,
    FactCheckResult,
    ProviderNotConfigured,
    RewriteRequest,
    TriageProvider,
)
from live_factcheck.providers.decider import DeciderTriageProvider
from live_factcheck.providers.embeddings import HashingEmbedder, RemoteEmbedder
from live_factcheck.providers.jev import JevTriageProvider


class UnconfiguredContradictionJudge(ContradictionJudge):
    async def judge(self, request: ContradictionRequest) -> ContradictionResult:
        del request
        return ContradictionResult(
            contradicts=False,
            confidence=0.0,
            explanation="Contradiction judge is not configured.",
        )


class PassthroughRewriter(ClaimRewriter):
    async def rewrite(self, request: RewriteRequest) -> str:
        return request.text


class PerplexityFactChecker(FactChecker):
    """Track C replaces `check` with Perplexity Fast plus JevEvidenceJudge."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    async def check(self, request: FactCheckRequest) -> FactCheckResult:
        del request
        if not self.settings.perplexity_api_key.strip():
            raise ProviderNotConfigured("perplexity-fast", "PERPLEXITY_API_KEY")
        raise NotImplementedError("Perplexity Fast plus Jev evidence composition is a Track C task.")


@dataclass
class LiveLanes:
    triage: TriageProvider
    rewriter: ClaimRewriter
    factchecker: FactChecker
    escalator: Escalator
    embedder: EmbeddingProvider
    judge: ContradictionJudge


def build_live_lanes(settings: Settings) -> LiveLanes:
    if settings.triage_provider == "decider":
        triage: TriageProvider = DeciderTriageProvider(settings.perplexity_api_key, settings.decider_model)
    else:
        triage = JevTriageProvider(settings.typesafe_api_key, settings.triage_model)

    factchecker = PerplexityFactChecker(settings)
    rewriter, escalator = _chat_lanes(settings)

    if settings.embedding_provider == "remote":
        embedder: EmbeddingProvider = RemoteEmbedder(settings.embedding_api_key, settings.embedding_model)
    else:
        embedder = HashingEmbedder()

    return LiveLanes(
        triage=triage,
        rewriter=rewriter,
        factchecker=factchecker,
        escalator=escalator,
        embedder=embedder,
        judge=UnconfiguredContradictionJudge(),
    )


def _chat_lanes(settings: Settings) -> tuple[ClaimRewriter, Escalator]:
    """Anthropic or OpenAI. A missing key falls back to a passthrough rewriter."""

    if settings.chat_provider == "openai":
        escalator: Escalator = OpenAIEscalator(settings.openai_api_key, settings.escalation_model)
        if settings.openai_api_key.strip() and settings.rewrite_model.strip():
            return OpenAIRewriter(settings.openai_api_key, settings.rewrite_model), escalator
        return PassthroughRewriter(), escalator
    escalator = AnthropicEscalator(settings.anthropic_api_key, settings.escalation_model)
    if settings.anthropic_api_key.strip() and settings.rewrite_model.strip():
        return AnthropicRewriter(settings.anthropic_api_key, settings.rewrite_model), escalator
    return PassthroughRewriter(), escalator
