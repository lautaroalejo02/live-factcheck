"""One-shot text completion over the configured chat provider, for offline extraction steps.

The live lanes (rewrite, escalation) have their own typed providers. This is the plain
`complete(system, user) -> str` shape that slow-path steps need: the clip tool's video
copy (`clip/factclip/videocopy.py`) and the primary-source identification
(`providers/primary_source.py`).

Reasoning is off on the Perplexity Orchestrator API: there reasoning tokens count
against `max_tokens`, and at "low" a reasoning model spent all 4096 tokens on thinking
and returned empty content. Extraction and rewriting to a length limit do not need it.
"""

from __future__ import annotations

from collections.abc import Awaitable
from typing import Protocol

from live_factcheck.providers.http import ESCALATION_TIMEOUT_S


class TextCompleter(Protocol):
    name: str

    def complete(self, system: str, user: str) -> Awaitable[str]: ...


class AnthropicCompleter:
    def __init__(self, api_key: str, model: str, *, max_tokens: int = 2048, timeout_s: float = ESCALATION_TIMEOUT_S) -> None:
        self.api_key, self.model, self.name = api_key, model, f"anthropic/{model}"
        self.max_tokens, self.timeout_s = max_tokens, timeout_s

    async def complete(self, system: str, user: str) -> str:
        from live_factcheck.providers.anthropic_text import ANTHROPIC_URL, anthropic_headers, parse_anthropic_text
        from live_factcheck.providers.http import post_json

        payload = await post_json(
            "anthropic-completion",
            ANTHROPIC_URL,
            headers=anthropic_headers(self.api_key),
            body={
                "model": self.model,
                "max_tokens": self.max_tokens,
                "system": system,
                "messages": [{"role": "user", "content": user}],
            },
            timeout_s=self.timeout_s,
            secret=self.api_key,
        )
        return parse_anthropic_text("anthropic-completion", payload)


class ChatCompletionsCompleter:
    def __init__(
        self,
        provider: str,
        api_key: str,
        model: str,
        url: str,
        *,
        max_tokens: int | None,
        effort: str | None,
        timeout_s: float = ESCALATION_TIMEOUT_S,
    ) -> None:
        self.provider, self.api_key, self.model, self.url = provider, api_key, model, url
        self.max_tokens, self.effort, self.timeout_s = max_tokens, effort, timeout_s
        self.name = f"{provider}/{model}"

    def body(self, system: str, user: str) -> dict[str, object]:
        body: dict[str, object] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        }
        if self.max_tokens:
            body["max_tokens"] = self.max_tokens
        if self.effort:
            body["reasoning_effort"] = self.effort
        return body

    async def complete(self, system: str, user: str) -> str:
        from live_factcheck.providers.openai_text import parse_chat_completion_text, post_chat

        payload = await post_chat(
            f"{self.provider}-completion", self.url, self.api_key, self.body(system, user), timeout_s=self.timeout_s, client=None
        )
        return parse_chat_completion_text(f"{self.provider}-completion", payload)


def completer_for(settings: object, model: str = "") -> TextCompleter | None:
    """The configured chat provider (`CHAT_PROVIDER`) with `model`, else the escalation model,
    else the rewrite model. None when the provider's key or every model is empty."""

    model = (model or getattr(settings, "escalation_model", "") or getattr(settings, "rewrite_model", "") or "").strip()
    if not model:
        return None
    provider = getattr(settings, "chat_provider", "anthropic")
    if provider == "perplexity":
        from live_factcheck.providers.perplexity_chat import perplexity_chat_url

        key = str(getattr(settings, "perplexity_api_key", "")).strip()
        if not key:
            return None
        url = perplexity_chat_url(settings.perplexity_base_url, settings.perplexity_chat_path)  # type: ignore[attr-defined]
        return ChatCompletionsCompleter("perplexity", key, model, url, max_tokens=4096, effort="none")
    if provider == "openai":
        from live_factcheck.providers.openai_text import OPENAI_URL

        key = str(getattr(settings, "openai_api_key", "")).strip()
        return ChatCompletionsCompleter("openai", key, model, OPENAI_URL, max_tokens=None, effort=None) if key else None
    key = str(getattr(settings, "anthropic_api_key", "")).strip()
    return AnthropicCompleter(key, model) if key else None
