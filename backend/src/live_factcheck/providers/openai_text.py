"""OpenAI Chat Completions transport for claim rewrite and reasoning escalation.

Confirmed against https://developers.openai.com/api/reference/resources/chat
(platform.openai.com/docs/api-reference/chat/create redirects there; checked 2026-12-18):

POST https://api.openai.com/v1/chat/completions
Auth: Authorization: Bearer $OPENAI_API_KEY
Body: {"model", "messages": [{"role": "system"|"user", "content"}]}
      `max_tokens` is deprecated and rejected by o-series models, so these
      bodies send no token cap. `system` is still an accepted role.
Response: {"choices": [{"message": {"role": "assistant", "content": str|null}}]}

Same job as the Anthropic adapter. `CHAT_PROVIDER=openai` selects it.
Model ids stay in `REWRITE_MODEL` and `ESCALATION_MODEL`. This scaffold does
not guess a snapshot. A small fast model rewrites. A reasoning-tier model escalates.

The OpenAI-compatible helpers here (`post_chat_completion`, the two lane
classes) are also used for Perplexity's Orchestrator API (`perplexity_chat.py`).
"""

import httpx

from live_factcheck.config import key_configured
from live_factcheck.providers.anthropic_text import (
    build_escalation_body,
    build_rewrite_body,
    clean_rewrite,
    parse_escalation_text,
)
from live_factcheck.providers.base import (
    ClaimRewriter,
    EscalationRequest,
    Escalator,
    FactCheckResult,
    ProviderNotConfigured,
    ProviderUnavailable,
    RewriteRequest,
)
from live_factcheck.providers.http import ESCALATION_TIMEOUT_S, REWRITE_TIMEOUT_S, bearer, post_json

OPENAI_URL = "https://api.openai.com/v1/chat/completions"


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


def parse_chat_completion_text(provider: str, payload: dict[str, object]) -> str:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        raise ProviderUnavailable(provider, "response has no choices")
    message = choices[0].get("message")
    if not isinstance(message, dict):
        raise ProviderUnavailable(provider, "response choice has no message")
    content = message.get("content")
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        # Some OpenAI-compatible hosts return content parts.
        return "".join(
            str(part.get("text"))
            for part in content
            if isinstance(part, dict) and isinstance(part.get("text"), str)
        )
    raise ProviderUnavailable(provider, "message content is not text")


class ChatCompletionsRewriter(ClaimRewriter):
    """Rewrite over any OpenAI-compatible chat-completions endpoint."""

    provider = "openai-rewrite"
    key_env = "OPENAI_API_KEY"
    max_tokens: int | None = None

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        url: str = OPENAI_URL,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = REWRITE_TIMEOUT_S,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.url = url
        self.client = client
        self.timeout_s = timeout_s

    def build_body(self, request: RewriteRequest) -> dict[str, object]:
        body = build_openai_rewrite_body(request, self.model.strip())
        if self.max_tokens:
            body["max_tokens"] = self.max_tokens
        return body

    async def rewrite(self, request: RewriteRequest) -> str:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured(self.provider, self.key_env)
        if not self.model.strip():
            raise ProviderNotConfigured(self.provider, "REWRITE_MODEL")
        payload = await post_json(
            self.provider,
            self.url,
            headers=bearer(self.api_key),
            body=self.build_body(request),
            timeout_s=self.timeout_s,
            client=self.client,
            secret=self.api_key,
        )
        return clean_rewrite(parse_chat_completion_text(self.provider, payload))


class ChatCompletionsEscalator(Escalator):
    """Escalation over any OpenAI-compatible chat-completions endpoint."""

    provider = "openai-escalation"
    key_env = "OPENAI_API_KEY"
    max_tokens: int | None = None

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        url: str = OPENAI_URL,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = ESCALATION_TIMEOUT_S,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.url = url
        self.client = client
        self.timeout_s = timeout_s

    def build_body(self, request: EscalationRequest) -> dict[str, object]:
        body = build_openai_escalation_body(request, self.model.strip())
        if self.max_tokens:
            body["max_tokens"] = self.max_tokens
        return body

    async def escalate(self, request: EscalationRequest) -> FactCheckResult:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured(self.provider, self.key_env)
        if not self.model.strip():
            raise ProviderNotConfigured(self.provider, "ESCALATION_MODEL")
        payload = await post_json(
            self.provider,
            self.url,
            headers=bearer(self.api_key),
            body=self.build_body(request),
            timeout_s=self.timeout_s,
            client=self.client,
            secret=self.api_key,
        )
        return parse_escalation_text(parse_chat_completion_text(self.provider, payload), request.fast)


class OpenAIRewriter(ChatCompletionsRewriter):
    provider = "openai-rewrite"
    key_env = "OPENAI_API_KEY"


class OpenAIEscalator(ChatCompletionsEscalator):
    provider = "openai-escalation"
    key_env = "OPENAI_API_KEY"
