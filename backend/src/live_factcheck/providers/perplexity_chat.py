"""Perplexity chat for claim rewrite and escalation (`CHAT_PROVIDER=perplexity`).

Sonar Chat Completions (`POST /chat/completions`) stopped being supported on
2026-09-27 per https://docs.perplexity.ai/api-reference/chat-completions-post,
so this adapter uses the Orchestrator API, which Perplexity recommends for
direct model access with your own prompts and no web search.

Confirmed against https://docs.perplexity.ai/docs/orchestrator/quickstart.md
(checked 2026-12-18):

POST {PERPLEXITY_BASE_URL}{PERPLEXITY_CHAT_PATH}
     default https://api.perplexity.ai/orchestrator/v1/chat/completions
Auth: Authorization: Bearer $PERPLEXITY_API_KEY (the same key as Search and Decider)
Body: OpenAI chat-completions format: {"model", "max_tokens", "messages"}
Model ids: provider/model, for example "perplexity/glm-5.3" or
     "anthropic/claude-sonnet-5-5". The catalog is
     https://docs.perplexity.ai/docs/orchestrator/models.md.
Response: {"choices": [{"message": {"content", "reasoning_content"?}}], "usage"}

The quickstart examples only show a `user` message. The `system` role is
assumed to be accepted because the endpoint is OpenAI-compatible; it is not
confirmed on that page. Reasoning models (GLM reasons by default) spend output
tokens on `reasoning_content`, so `max_tokens` here is generous.
"""

import httpx

from live_factcheck.providers.http import ESCALATION_TIMEOUT_S, REWRITE_TIMEOUT_S
from live_factcheck.providers.openai_text import ChatCompletionsEscalator, ChatCompletionsRewriter

DEFAULT_BASE_URL = "https://api.perplexity.ai"
DEFAULT_CHAT_PATH = "/orchestrator/v1/chat/completions"


def perplexity_chat_url(base_url: str = DEFAULT_BASE_URL, path: str = DEFAULT_CHAT_PATH) -> str:
    return f"{base_url.rstrip('/')}/{path.lstrip('/')}"


class PerplexityRewriter(ChatCompletionsRewriter):
    provider = "perplexity-rewrite"
    key_env = "PERPLEXITY_API_KEY"
    max_tokens = 1024
    # A rewrite is a copy-edit. No reasoning keeps it well under a second.
    reasoning_effort = "none"

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        url: str | None = None,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = REWRITE_TIMEOUT_S,
    ) -> None:
        super().__init__(api_key, model, url=url or perplexity_chat_url(), client=client, timeout_s=timeout_s)


class PerplexityEscalator(ChatCompletionsEscalator):
    provider = "perplexity-escalation"
    key_env = "PERPLEXITY_API_KEY"
    max_tokens = 4096
    # Measured on real claims: default effort took 5 to 15 s and sometimes spent the
    # whole token budget on reasoning, leaving no answer. Low effort reads the snippets.
    reasoning_effort = "low"

    def __init__(
        self,
        api_key: str,
        model: str,
        *,
        url: str | None = None,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = ESCALATION_TIMEOUT_S,
    ) -> None:
        super().__init__(api_key, model, url=url or perplexity_chat_url(), client=client, timeout_s=timeout_s)
