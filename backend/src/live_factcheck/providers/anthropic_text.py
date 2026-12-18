"""Anthropic message skeletons for claim rewrite and reasoning escalation.

POST https://api.anthropic.com/v1/messages
Auth: x-api-key: $ANTHROPIC_API_KEY
Header: anthropic-version: 2023-06-01

Model ids are operator-set (`REWRITE_MODEL`, `ESCALATION_MODEL`). The product
target for rewrite is a Haiku-class model. Escalation is a reasoning-tier model.
This scaffold does not pick a snapshot id.
"""

from live_factcheck.config import key_configured
from live_factcheck.providers.base import (
    ClaimRewriter,
    EscalationRequest,
    Escalator,
    FactCheckResult,
    ProviderNotConfigured,
    RewriteRequest,
)
from live_factcheck.taxonomy import VERDICT_LABELS


def build_rewrite_body(request: RewriteRequest, model: str) -> dict[str, object]:
    return {
        "model": model,
        "max_tokens": 256,
        "system": (
            "Rewrite the current turn as one standalone factual claim. "
            "Resolve pronouns and ellipsis using the window. "
            "Return only the claim, with no preamble. "
            "If the turn has no factual claim, return an empty string."
        ),
        "messages": [
            {
                "role": "user",
                "content": f"Window:\n{request.window_text}\n\nCurrent turn:\n{request.text}",
            }
        ],
    }


def build_escalation_body(request: EscalationRequest, model: str) -> dict[str, object]:
    sources = "\n".join(f"- {item.title}: {item.url}" for item in request.fast.sources) or "(none)"
    return {
        "model": model,
        "max_tokens": 512,
        "system": (
            "You are reviewing a fast fact-check. Answer with one JSON object and no markdown: "
            '{"verdict":"supported|refuted|uncertain|misleading","confidence":0.0,"explanation":"..."}'
        ),
        "messages": [
            {
                "role": "user",
                "content": (
                    f"Claim:\n{request.claim}\n\n"
                    f"Fast verdict: {request.fast.verdict} ({request.fast.confidence})\n"
                    f"Fast explanation: {request.fast.explanation}\n"
                    f"Numerical or temporal: {request.numerical_or_temporal}\n"
                    f"Sources:\n{sources}"
                ),
            }
        ],
    }


def parse_escalation_text(text: str, fallback: FactCheckResult) -> FactCheckResult:
    """Best-effort parse. Invalid model output keeps the fast result and says so."""

    import json

    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end <= start:
        return fallback.model_copy(
            update={"escalated": True, "explanation": fallback.explanation + " Escalation returned no JSON."}
        )
    try:
        payload = json.loads(text[start : end + 1])
    except json.JSONDecodeError:
        return fallback.model_copy(
            update={"escalated": True, "explanation": fallback.explanation + " Escalation returned invalid JSON."}
        )
    verdict = payload.get("verdict", fallback.verdict)
    if verdict not in VERDICT_LABELS:
        verdict = fallback.verdict
    confidence = payload.get("confidence", fallback.confidence)
    if not isinstance(confidence, (int, float)):
        confidence = fallback.confidence
    explanation = payload.get("explanation")
    if not isinstance(explanation, str) or not explanation.strip():
        explanation = fallback.explanation
    return FactCheckResult(
        verdict=verdict,
        confidence=max(0.0, min(1.0, float(confidence))),
        explanation=explanation.strip(),
        sources=fallback.sources,
        escalated=True,
    )


class AnthropicRewriter(ClaimRewriter):
    def __init__(self, api_key: str, model: str) -> None:
        self.api_key = api_key
        self.model = model

    async def rewrite(self, request: RewriteRequest) -> str:
        del request
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("anthropic-rewrite", "ANTHROPIC_API_KEY")
        if not self.model.strip():
            raise ProviderNotConfigured("anthropic-rewrite", "REWRITE_MODEL")
        raise NotImplementedError("Anthropic rewrite HTTP is a Track C task. POST build_rewrite_body.")


class AnthropicEscalator(Escalator):
    def __init__(self, api_key: str, model: str) -> None:
        self.api_key = api_key
        self.model = model

    async def escalate(self, request: EscalationRequest) -> FactCheckResult:
        del request
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("anthropic-escalation", "ANTHROPIC_API_KEY")
        if not self.model.strip():
            raise ProviderNotConfigured("anthropic-escalation", "ESCALATION_MODEL")
        raise NotImplementedError("Anthropic escalation HTTP is a Track C task. POST build_escalation_body.")
