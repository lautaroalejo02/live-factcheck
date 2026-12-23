"""Build the live provider set from settings.

Replay does not use this factory. It builds mocks from the fixture so a test
never needs an API key.
"""

import asyncio
import logging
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
    ProviderUnavailable,
    RewriteRequest,
    TriageProvider,
)
from live_factcheck.providers.decider import DeciderEvidenceJudge, DeciderTriageProvider
from live_factcheck.providers.contradiction import DeciderContradictionJudge
from live_factcheck.providers.embeddings import (
    LOCAL_MIN_COSINE,
    PERPLEXITY_MIN_COSINE,
    HashingEmbedder,
    LocalEmbedder,
    PerplexityEmbedder,
)
from live_factcheck.providers.jev import EvidenceJudge, JevEvidenceJudge, JevTriageProvider
from live_factcheck.providers.perplexity_chat import PerplexityEscalator, PerplexityRewriter, perplexity_chat_url
from live_factcheck.providers.perplexity_search import (
    PerplexityFastSearch,
    merge_results,
    parse_search_results,
    render_snippets,
)
from live_factcheck.providers.source_priority import SourcePolicy
from live_factcheck.statement_context import usable

logger = logging.getLogger(__name__)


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
    """Perplexity Fast Search, source ranking, then an evidence judge over the snippets.

    One search as before. Its results are re-ranked by source tier (official,
    international, fact-checker, reference media, the rest), blocked domains
    are dropped, and the judge sees official snippets tagged. If none of the
    results is from an authoritative tier, one more search restricted to the
    priority domains runs, capped by `SOURCE_PRIORITY_SECOND_SEARCH_TIMEOUT_S`;
    when it is slow, fails, or finds nothing, the first results stand.

    The returned result carries the ranked `sources` and the rendered snippets
    (`evidence`, internal) so the escalator can review the same documents.
    """

    def __init__(
        self,
        settings: Settings,
        *,
        search: PerplexityFastSearch | None = None,
        judge: EvidenceJudge | None = None,
        policy: SourcePolicy | None = None,
    ) -> None:
        self.settings = settings
        self.search = search or PerplexityFastSearch(
            settings.perplexity_api_key,
            base_url=settings.perplexity_base_url,
            max_results=settings.perplexity_search_max_results,
            country=settings.perplexity_search_country,
        )
        self.judge = judge or evidence_judge_for(settings)
        self.policy = policy or SourcePolicy.from_settings(settings)

    async def check(self, request: FactCheckRequest) -> FactCheckResult:
        if not self.settings.perplexity_api_key.strip():
            raise ProviderNotConfigured("perplexity-fast", "PERPLEXITY_API_KEY")
        denylist = self.policy.denylist()
        first = await (
            self.search.search(request.claim, domain_filter=denylist) if denylist else self.search.search(request.claim)
        )
        results = merge_results(first)
        if self.settings.source_priority_second_search and not self.policy.has_authoritative(results):
            extra = await self._priority_search(request.claim)
            if extra is not None:
                results = merge_results(first, extra)
        ranked = self.policy.rank_results(results, limit=getattr(self.search, "max_results", None))
        payload = {**first, "results": ranked}
        sources = parse_search_results(payload)
        context = usable(request.context)
        snippets = render_snippets(payload, self.policy, context.date_on() if context is not None else None)
        judged = await self.judge.judge(request, snippets)
        return judged.model_copy(update={"sources": sources, "evidence": snippets})

    async def _priority_search(self, claim: str) -> dict[str, object] | None:
        """The optional second search. None when it is off, times out, or fails: never raises for those."""

        allowlist = self.policy.allowlist()
        if not allowlist:
            return None
        timeout_s = max(0.1, self.settings.source_priority_second_search_timeout_s)
        try:
            return await asyncio.wait_for(
                self.search.search(claim, domain_filter=allowlist, timeout_s=timeout_s),
                timeout=timeout_s,
            )
        except (ProviderUnavailable, TimeoutError) as exc:
            logger.info("priority-domain search skipped: %s", type(exc).__name__)
            return None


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

    return LiveLanes(
        triage=triage,
        rewriter=rewriter,
        factchecker=factchecker,
        escalator=escalator,
        embedder=embedder_for(settings),
        judge=contradiction_judge_for(settings),
    )


def embedder_for(settings: Settings) -> EmbeddingProvider:
    """EMBEDDING_PROVIDER: perplexity, local, or the hashing baseline for anything else."""

    floor = settings.embedding_min_cosine
    if settings.embedding_provider == "perplexity":
        return PerplexityEmbedder(
            settings.perplexity_api_key,
            settings.embedding_model,
            base_url=settings.perplexity_base_url,
            min_cosine=PERPLEXITY_MIN_COSINE if floor is None else floor,
        )
    if settings.embedding_provider == "local":
        return LocalEmbedder(
            settings.embedding_model,
            cache_dir=settings.embedding_cache_dir,
            min_cosine=LOCAL_MIN_COSINE if floor is None else floor,
        )
    embedder = HashingEmbedder()
    if floor is not None:
        embedder.min_cosine = floor
    return embedder


def contradiction_judge_for(settings: Settings) -> ContradictionJudge:
    """CONTRADICTION_PROVIDER=decider asks Decider. Anything else never alerts."""

    if settings.contradiction_provider == "decider":
        return DeciderContradictionJudge(
            settings.perplexity_api_key,
            settings.contradiction_model.strip() or settings.decider_model,
            base_url=settings.perplexity_base_url,
        )
    return UnconfiguredContradictionJudge()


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
