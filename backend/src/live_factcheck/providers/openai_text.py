"""OpenAI chat skeletons for claim rewrite and reasoning escalation.

POST https://api.openai.com/v1/chat/completions
Auth: Authorization: Bearer $OPENAI_API_KEY

Same job as the Anthropic adapter. `CHAT_PROVIDER=openai` selects it.
Model ids stay in `REWRITE_MODEL` and `ESCALATION_MODEL`. This scaffold does
not guess a snapshot. A small fast model rewrites. A reasoning-tier model escalates.
"""

from live_factcheck.config import key_configured
from live_factcheck.providers.anthropic_text import build_escalation_body, build_rewrite_body
from live_factcheck.providers.base import (
    ClaimRewriter,
    EscalationRequest,
    Escalator,
    FactCheckResult,
    ProviderNotConfigured,
    RewriteRequest,
)


def build_openai_rewrite_body(request: RewriteRequest, model: str) -> dict[str, object]:
    anthropic = build_rewrite_body(request, model)
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": anthropic["system"]},
            *anthropic["messages"],  # type: ignore[misc]
        ],
    }


def build_openai_escalation_body(request: EscalationRequest, model: str) -> dict[str, object]:
    anthropic = build_escalation_body(request, model)
    return {
        "model": model,
        "messages": [
            {"role": "system", "content": anthropic["system"]},
            *anthropic["messages"],  # type: ignore[misc]
        ],
    }


class OpenAIRewriter(ClaimRewriter):
    def __init__(self, api_key: str, model: str) -> None:
        self.api_key = api_key
        self.model = model

    async def rewrite(self, request: RewriteRequest) -> str:
        del request
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("openai-rewrite", "OPENAI_API_KEY")
        if not self.model.strip():
            raise ProviderNotConfigured("openai-rewrite", "REWRITE_MODEL")
        raise NotImplementedError("OpenAI rewrite HTTP is the P0 fact-check track. POST build_openai_rewrite_body.")


class OpenAIEscalator(Escalator):
    def __init__(self, api_key: str, model: str) -> None:
        self.api_key = api_key
        self.model = model

    async def escalate(self, request: EscalationRequest) -> FactCheckResult:
        del request
        if not key_configured(self.api_key):
            raise ProviderNotConfigured("openai-escalation", "OPENAI_API_KEY")
        if not self.model.strip():
            raise ProviderNotConfigured("openai-escalation", "ESCALATION_MODEL")
        raise NotImplementedError(
            "OpenAI escalation HTTP is the P0 fact-check track. POST build_openai_escalation_body."
        )
