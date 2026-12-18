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
from live_factcheck.providers.decider import DeciderEvidenceJudge, DeciderTriageProvider
from live_factcheck.providers.embeddings import HashingEmbedder, RemoteEmbedder
from live_factcheck.providers.jev import EvidenceJudge, JevEvidenceJudge, JevTriageProvider
from live_factcheck.providers.perplexity_chat import PerplexityEscalator, PerplexityRewriter, perplexity_chat_url
from live_factcheck.providers.perplexity_search import PerplexityFastSearch, parse_search_results, render_snippets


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


def evidence_judge_for(settings: Settings) -> EvidenceJudge:
    """Decider when triage is Decider or no TypeSafe key is set. Jev otherwise."""

    if settings.triage_provider == "decider" or not settings.typesafe_api_key.strip():
        return DeciderEvidenceJudge(
            settings.perplexity_api_key,
            settings.decider_model,
            base_url=settings.perplexity_base_url,
        )
    return JevEvidenceJudge(settings.typesafe_api_key, settings.triage_model)


class PerplexityFactChecker(FactChecker):
    """Perplexity Fast Search, then an evidence judge over the snippets.

    The returned result carries the search `sources` and the rendered snippets
    (`evidence`, internal) so the escalator can review the same documents.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        search: PerplexityFastSearch | None = None,
        judge: EvidenceJudge | None = None,
    ) -> None:
        self.settings = settings
        self.search = search or PerplexityFastSearch(
            settings.perplexity_api_key,
            base_url=settings.perplexity_base_url,
            max_results=settings.perplexity_search_max_results,
            country=settings.perplexity_search_country,
        )
        self.judge = judge or evidence_judge_for(settings)

    async def check(self, request: FactCheckRequest) -> FactCheckResult:
        if not self.settings.perplexity_api_key.strip():
            raise ProviderNotConfigured("perplexity-fast", "PERPLEXITY_API_KEY")
        payload = await self.search.search(request.claim)
        sources = parse_search_results(payload)
        snippets = render_snippets(payload)
        judged = await self.judge.judge(request, snippets)
        return judged.model_copy(update={"sources": sources, "evidence": snippets})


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
        triage: TriageProvider = DeciderTriageProvider(
            settings.perplexity_api_key,
            settings.decider_model,
            base_url=settings.perplexity_base_url,
        )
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
    """Anthropic, OpenAI, or Perplexity. A missing key or model falls back to a passthrough rewriter.

    The escalator is always built; with a missing key or model it raises
    ProviderNotConfigured, and the pipeline then withholds a fast `supported`.
    """

    if settings.chat_provider == "perplexity":
        url = perplexity_chat_url(settings.perplexity_base_url, settings.perplexity_chat_path)
        escalator: Escalator = PerplexityEscalator(settings.perplexity_api_key, settings.escalation_model, url=url)
        if settings.perplexity_api_key.strip() and settings.rewrite_model.strip():
            return PerplexityRewriter(settings.perplexity_api_key, settings.rewrite_model, url=url), escalator
        return PassthroughRewriter(), escalator
    if settings.chat_provider == "openai":
        escalator = OpenAIEscalator(settings.openai_api_key, settings.escalation_model)
        if settings.openai_api_key.strip() and settings.rewrite_model.strip():
            return OpenAIRewriter(settings.openai_api_key, settings.rewrite_model), escalator
        return PassthroughRewriter(), escalator
    escalator = AnthropicEscalator(settings.anthropic_api_key, settings.escalation_model)
    if settings.anthropic_api_key.strip() and settings.rewrite_model.strip():
        return AnthropicRewriter(settings.anthropic_api_key, settings.rewrite_model), escalator
    return PassthroughRewriter(), escalator
