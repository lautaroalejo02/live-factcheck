"""Reasoning effort, the 400 fallback, and the single retry on HTTP 429."""

import asyncio
import json
from typing import Any

import httpx
import pytest

from live_factcheck.providers import http as http_module
from live_factcheck.providers.base import FactCheckResult, EscalationRequest, ProviderUnavailable, RewriteRequest
from live_factcheck.providers.perplexity_chat import PerplexityEscalator, PerplexityRewriter

API_KEY = "pplx-test-key"
CLAIM = "La pobreza bajó al treinta y ocho por ciento."


def _reply(text: str) -> dict[str, Any]:
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


def _client(handler: Any) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _escalation() -> EscalationRequest:
    fast = FactCheckResult(verdict="supported", confidence=0.6, explanation="rápida")
    return EscalationRequest(utterance_id="u1", claim=CLAIM, fast=fast, numerical_or_temporal=True)


@pytest.fixture(autouse=True)
def _no_retry_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(http_module, "RATE_LIMIT_DEFAULT_WAIT_S", 0.0)


def test_perplexity_rewrite_asks_for_no_reasoning_and_escalation_for_low() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        text = CLAIM if len(bodies) == 1 else '{"verdict":"refuted","confidence":0.9,"explanation":"No coincide."}'
        return httpx.Response(200, json=_reply(text))

    async def scenario() -> None:
        client = _client(handler)
        await PerplexityRewriter(API_KEY, "perplexity/glm-5.3-flash", client=client).rewrite(
            RewriteRequest(utterance_id="u1", text=CLAIM, window_text=CLAIM)
        )
        result = await PerplexityEscalator(API_KEY, "amazon/ergo-1.0", client=client).escalate(_escalation())
        assert result.verdict == "refuted"

    asyncio.run(scenario())
    assert bodies[0]["reasoning_effort"] == "none"
    assert bodies[1]["reasoning_effort"] == "low"


def test_a_model_that_rejects_reasoning_effort_is_retried_without_it() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(body)
        if "reasoning_effort" in body:
            return httpx.Response(400, json={"error": {"type": "invalid_request_error", "message": "unsupported effort"}})
        return httpx.Response(200, json=_reply('{"verdict":"misleading","confidence":0.8,"explanation":"Mezcla datos."}'))

    result = asyncio.run(PerplexityEscalator(API_KEY, "some/model", client=_client(handler)).escalate(_escalation()))
    assert result.verdict == "misleading"
    assert len(bodies) == 2
    assert "reasoning_effort" not in bodies[1]


def test_one_rate_limited_reply_is_retried_and_then_succeeds() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"retry-after": "0"}, json={"error": {"type": "rate_limit_error"}})
        return httpx.Response(200, json=_reply('{"verdict":"supported","confidence":0.9,"explanation":"Coincide."}'))

    result = asyncio.run(PerplexityEscalator(API_KEY, "amazon/ergo-1.0", client=_client(handler)).escalate(_escalation()))
    assert result.verdict == "supported"
    assert calls == 2


def test_a_persistent_rate_limit_fails_after_one_retry() -> None:
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(429, headers={"retry-after": "0"}, json={"error": {"type": "rate_limit_error"}})

    with pytest.raises(ProviderUnavailable) as raised:
        asyncio.run(PerplexityEscalator(API_KEY, "amazon/ergo-1.0", client=_client(handler)).escalate(_escalation()))
    assert "429" in str(raised.value)
    assert calls == 2


def test_retry_wait_is_capped() -> None:
    response = httpx.Response(429, headers={"retry-after": "120"})
    assert http_module._retry_delay_s(response) == http_module.RATE_LIMIT_MAX_WAIT_S
