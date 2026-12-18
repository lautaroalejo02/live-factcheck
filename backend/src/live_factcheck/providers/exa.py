"""Exa Decisions skeleton.

POST https://api.exa.ai/search
Auth: x-api-key: $EXA_API_KEY

`decisions` attaches up to 100 Choice / Noul / Score questions to one search.
Exa bills the underlying search type; decisions add no extra charge on the
published pricing page. The verdict below is a Choice over supported, refuted,
misleading, and uncertain. Confirm region availability before a demo that
must run outside the US: the December 2026 launch post said the EU endpoint
was not included yet, and later docs have described broader availability.
"""

from live_factcheck.config import key_configured
from live_factcheck.protocol import SourceLink
from live_factcheck.providers.base import FactCheckRequest, FactCheckResult, FactChecker, ProviderNotConfigured
from live_factcheck.providers.perplexity_search import parse_search_results
from live_factcheck.taxonomy import VERDICT_LABELS


def build_exa_decisions_request(request: FactCheckRequest) -> dict[str, object]:
    return {
        "query": request.claim,
        "type": "fast",
        "numResults": 5,
        "contents": {"highlights": True},
        "decisions": {
            "verdict": {
                "type": "choice",
                "instructions": "Do these results support, refute, or leave the claim uncertain?",
                "criteria": {
                    "supported": "The results entail the claim.",
                    "refuted": "The results contradict the claim.",
                    "misleading": "The results show a material omission or distortion.",
                    "uncertain": "The results are not sufficient to decide.",
                },
            }
        },
    }


def parse_exa_decision(payload: dict[str, object], sources: list[SourceLink]) -> FactCheckResult:
    verdict = "uncertain"
    confidence = 0.0
    decisions = payload.get("decisions")
    if isinstance(decisions, dict):
        block = decisions.get("verdict")
        if isinstance(block, dict) and isinstance(block.get("choice"), str):
            choice = str(block["choice"])
            if choice in VERDICT_LABELS:
                verdict = choice
            raw = block.get("confidence", 0.0)
            if isinstance(raw, (int, float)):
                confidence = max(0.0, min(1.0, float(raw)))
    return FactCheckResult(
        verdict=verdict,  # type: ignore[arg-type]
        confidence=confidence,
        explanation="Verdict from Exa Decisions over the retrieved results.",
        sources=sources,
        escalated=False,
    )


class ExaDecisionsChecker(FactChecker):
    def __init__(self, api_key: str) -> None:
        self.api_key = api_key

    async def check(self, request: FactCheckRequest) -> FactCheckResult:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("exa-decisions", "EXA_API_KEY")
        raise NotImplementedError("Exa Decisions HTTP is a Track C task. POST build_exa_decisions_request.")


def sources_from_exa(payload: dict[str, object]) -> list[SourceLink]:
    """Accept either `results` (Exa) or the shared parser's shape."""

    if "results" in payload:
        return parse_search_results(payload)
    return []
