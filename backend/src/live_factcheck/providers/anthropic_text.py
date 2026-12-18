"""Anthropic Messages transport for claim rewrite and reasoning escalation.

Confirmed against https://platform.claude.com/docs/en/api/messages,
https://platform.claude.com/docs/en/api/versioning and
https://platform.claude.com/docs/en/api/errors (checked 2026-12-18):

POST https://api.anthropic.com/v1/messages
Auth: x-api-key: $ANTHROPIC_API_KEY
Header: anthropic-version: 2023-06-01 (a supported version; the bodies here
        send no field that a later version changed), content-type: application/json
Body: {"model", "max_tokens", "system", "messages": [{"role": "user", "content"}]}
Response: {"type": "message", "content": [blocks], "stop_reason", ...}. Only
        blocks with "type": "text" carry reply text; thinking blocks are skipped.
Errors: {"type": "error", "error": {"type", "message"}}; 429 rate limit, 529 overloaded.

Model ids are operator-set (`REWRITE_MODEL`, `ESCALATION_MODEL`). The product
target for rewrite is a Haiku-class model. Escalation is a reasoning-tier model.
This scaffold does not pick a snapshot id.
"""

import httpx

from live_factcheck.config import key_configured
from live_factcheck.providers.base import (
    ClaimRewriter,
    EscalationRequest,
    Escalator,
    FactCheckResult,
    ProviderNotConfigured,
    ProviderUnavailable,
    RewriteRequest,
)
from live_factcheck.providers.http import ESCALATION_TIMEOUT_S, REWRITE_TIMEOUT_S, post_json
from live_factcheck.providers.prompts import ESCALATION_SYSTEM, REWRITE_SYSTEM
from live_factcheck.taxonomy import VERDICT_LABELS

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
ANTHROPIC_VERSION = "2023-06-01"


def anthropic_headers(api_key: str) -> dict[str, str]:
    return {
        "x-api-key": api_key.strip(),
        "anthropic-version": ANTHROPIC_VERSION,
        "content-type": "application/json",
    }


def parse_anthropic_text(provider: str, payload: dict[str, object]) -> str:
    content = payload.get("content")
    if not isinstance(content, list):
        raise ProviderUnavailable(provider, "response has no content array")
    parts = [
        str(block.get("text"))
        for block in content
        if isinstance(block, dict) and block.get("type") == "text" and isinstance(block.get("text"), str)
    ]
    return "".join(parts)


def clean_rewrite(text: str) -> str:
    """Strip whitespace, a markdown fence, and one layer of wrapping quotes from a rewritten claim."""

    cleaned = text.strip()
    if cleaned.startswith("```"):
        # A model sometimes wraps the sentence in a fence, with or without a language tag.
        lines = cleaned.splitlines()
        body = lines[1:-1] if len(lines) >= 2 and lines[-1].strip() == "```" else lines[1:]
        cleaned = "\n".join(body).strip() if body else cleaned.strip("`").strip()
    for left, right in (('"', '"'), ("“", "”"), ("«", "»"), ("'", "'")):
        if len(cleaned) >= 2 and cleaned.startswith(left) and cleaned.endswith(right):
            cleaned = cleaned[1:-1].strip()
            break
    return cleaned


def build_rewrite_body(request: RewriteRequest, model: str) -> dict[str, object]:
    return {
        "model": model,
        "max_tokens": 256,
        "system": REWRITE_SYSTEM,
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
        "system": ESCALATION_SYSTEM,
        "messages": [
            {
                "role": "user",
                "content": (
                    f"Claim:\n{request.claim}\n\n"
                    f"Fast verdict: {request.fast.verdict} ({request.fast.confidence})\n"
                    f"Fast explanation: {request.fast.explanation}\n"
                    f"Numerical or temporal: {request.numerical_or_temporal}\n"
                    f"Sources:\n{sources}"
                    + (f"\n\nEvidence snippets:\n{request.fast.evidence}" if request.fast.evidence else "")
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
    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        url: str = ANTHROPIC_URL,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = REWRITE_TIMEOUT_S,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.url = url
        self.client = client
        self.timeout_s = timeout_s

    async def rewrite(self, request: RewriteRequest) -> str:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("anthropic-rewrite", "ANTHROPIC_API_KEY")
        if not self.model.strip():
            raise ProviderNotConfigured("anthropic-rewrite", "REWRITE_MODEL")
        payload = await post_json(
            "anthropic-rewrite",
            self.url,
            headers=anthropic_headers(self.api_key),
            body=build_rewrite_body(request, self.model.strip()),
            timeout_s=self.timeout_s,
            client=self.client,
            secret=self.api_key,
        )
        return clean_rewrite(parse_anthropic_text("anthropic-rewrite", payload))


class AnthropicEscalator(Escalator):
    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        url: str = ANTHROPIC_URL,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = ESCALATION_TIMEOUT_S,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.url = url
        self.client = client
        self.timeout_s = timeout_s

    async def escalate(self, request: EscalationRequest) -> FactCheckResult:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("anthropic-escalation", "ANTHROPIC_API_KEY")
        if not self.model.strip():
            raise ProviderNotConfigured("anthropic-escalation", "ESCALATION_MODEL")
        payload = await post_json(
            "anthropic-escalation",
            self.url,
            headers=anthropic_headers(self.api_key),
            body=build_escalation_body(request, self.model.strip()),
            timeout_s=self.timeout_s,
            client=self.client,
            secret=self.api_key,
        )
        return parse_escalation_text(parse_anthropic_text("anthropic-escalation", payload), request.fast)
