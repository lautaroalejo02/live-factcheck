"""Live provider transports on recorded-shape HTTP fixtures. No network.

Every transport is driven through `httpx.MockTransport`. Fixture bodies under
`tests/http_fixtures/` follow the response shapes in the vendor docs cited in
each provider module's docstring.
"""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from live_factcheck.config import REPO_ROOT, Settings, default_env_files
from live_factcheck.fixtures import FixtureUtterance
from live_factcheck.ledger import Ledger
from live_factcheck.pipeline import LaneServices, Pipeline
from live_factcheck.protocol import AlertCard, ErrorMessage, SourceLink
from live_factcheck.providers import http as provider_http
from live_factcheck.providers.anthropic_text import AnthropicEscalator, AnthropicRewriter
from live_factcheck.providers.base import (
    EscalationRequest,
    FactCheckRequest,
    FactCheckResult,
    ProviderNotConfigured,
    ProviderUnavailable,
    RewriteRequest,
    TriageRequest,
)
from live_factcheck.providers.decider import DeciderEvidenceJudge, DeciderTriageProvider
from live_factcheck.providers.decision import triage_state
from live_factcheck.providers.factory import (
    PassthroughRewriter,
    PerplexityFactChecker,
    build_live_lanes,
    evidence_judge_for,
)
from live_factcheck.providers.jev import JevEvidenceJudge, JevTriageProvider
from live_factcheck.providers.openai_text import OpenAIEscalator, OpenAIRewriter
from live_factcheck.providers.perplexity_chat import PerplexityEscalator, PerplexityRewriter
from live_factcheck.providers.perplexity_search import PerplexityFastSearch
from live_factcheck.taxonomy import Q_CLAIM_SPAN, Q_CLARITY, Q_FALLACY, Q_NOISE, Q_NUMERICAL, Q_VERIFIABLE

FIXTURES = Path(__file__).parent / "http_fixtures"
FAKE_KEY = "pplx-test-not-a-real-key-0000"
CLAIM_TEXT = "La inflación anual está en el dos por ciento."


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class Recorder:
    """MockTransport handler that records requests and answers from a function."""

    def __init__(self, respond: Callable[[httpx.Request], httpx.Response]) -> None:
        self.respond = respond
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self.respond(request)

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(transport=httpx.MockTransport(self))

    def body(self, index: int = -1) -> dict[str, Any]:
        return json.loads(self.requests[index].content)


def _ok(payload: dict[str, Any]) -> Callable[[httpx.Request], httpx.Response]:
    return lambda request: httpx.Response(200, json=payload)


def _triage_request() -> TriageRequest:
    return TriageRequest(
        utterance_id="u1",
        speaker_id="speaker_0",
        speaker_label="Ministro",
        text=CLAIM_TEXT,
        window_text=f"[Ministro] {CLAIM_TEXT}",
    )


def _fact_request() -> FactCheckRequest:
    return FactCheckRequest(utterance_id="u1", claim=CLAIM_TEXT, numerical_or_temporal=True)


def _fast() -> FactCheckResult:
    return FactCheckResult(
        verdict="refuted",
        confidence=0.86,
        explanation="fast",
        sources=[SourceLink(title="INDEC", url="https://www.indec.gob.ar/")],
        evidence="[1] INDEC (https://www.indec.gob.ar/)\nEl IPC acumuló 31,4%.",
    )


def _decider_triage_payload_for_state(state: str, text: str = CLAIM_TEXT) -> dict[str, Any]:
    payload = _fixture("decider_triage.json")
    start = state.index(text)
    payload["answers"][Q_CLAIM_SPAN]["spans"][0].update({"start": start, "end": start + len(text), "text": text})
    return payload


def _decider_triage_payload(request: TriageRequest) -> dict[str, Any]:
    return _decider_triage_payload_for_state(triage_state(request), request.text)


# ---------------------------------------------------------------- settings


def test_env_files_resolve_from_the_module_not_the_cwd() -> None:
    files = default_env_files()
    assert files[0] == REPO_ROOT / ".env"
    assert (REPO_ROOT / "backend" / "src" / "live_factcheck" / "config.py").is_file()


def test_dotenv_is_loaded_and_real_environment_wins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    repo_env = tmp_path / "repo.env"
    cwd_env = tmp_path / "cwd.env"
    repo_env.write_text(
        "PERPLEXITY_API_KEY=fake-from-repo-env\n"
        "CHAT_PROVIDER=perplexity\n"
        "REWRITE_MODEL=perplexity/fake-small\n"
        "TRIAGE_PROVIDER=decider\n",
        encoding="utf-8",
    )
    cwd_env.write_text("REWRITE_MODEL=perplexity/fake-override\n", encoding="utf-8")
    monkeypatch.setenv("TRIAGE_PROVIDER", "jev")

    settings = Settings(_env_file=(repo_env, cwd_env))

    assert settings.perplexity_api_key == "fake-from-repo-env"
    assert settings.chat_provider == "perplexity"
    assert settings.rewrite_model == "perplexity/fake-override"
    assert settings.triage_provider == "jev"


def test_tests_never_see_a_dotenv() -> None:
    settings = Settings()
    assert settings.perplexity_api_key == ""
    assert settings.triage_provider == "mock"
    assert settings.perplexity_base_url == "https://api.perplexity.ai"


# ---------------------------------------------------------------- search


def test_fast_search_request_and_parse() -> None:
    recorder = Recorder(_ok(_fixture("perplexity_search_fast.json")))

    async def run() -> dict[str, object]:
        async with recorder.client() as client:
            search = PerplexityFastSearch(FAKE_KEY, client=client, max_results=4, country="ar")
            return await search.search(CLAIM_TEXT)

    payload = asyncio.run(run())
    sent = recorder.requests[0]
    assert sent.method == "POST"
    assert str(sent.url) == "https://api.perplexity.ai/search"
    assert sent.headers["authorization"] == f"Bearer {FAKE_KEY}"
    assert recorder.body() == {
        "query": CLAIM_TEXT,
        "search_type": "fast",
        "max_results": 4,
        "country": "AR",
        "max_tokens_per_page": 512,
    }
    assert len(payload["results"]) == 3  # type: ignore[arg-type]


def test_fact_checker_runs_search_then_decider_and_keeps_sources() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/search":
            return httpx.Response(200, json=_fixture("perplexity_search_fast.json"))
        return httpx.Response(200, json=_fixture("decider_evidence.json"))

    recorder = Recorder(respond)

    async def run() -> FactCheckResult:
        async with recorder.client() as client:
            settings = Settings(perplexity_api_key=FAKE_KEY)
            checker = PerplexityFactChecker(
                settings,
                search=PerplexityFastSearch(FAKE_KEY, client=client),
                judge=DeciderEvidenceJudge(FAKE_KEY, client=client),
            )
            return await checker.check(_fact_request())

    result = asyncio.run(run())
    assert [request.url.path for request in recorder.requests] == ["/search", "/v1/decisions"]
    judge_body = recorder.body(1)
    assert judge_body["model"] == "pplx-decider-v1.3"
    assert set(judge_body) == {"model", "state", "questions"}
    assert set(judge_body["questions"]) == {"verdict"}
    assert judge_body["questions"]["verdict"]["type"] == "choice"
    assert "31,4%" in judge_body["state"]
    assert CLAIM_TEXT in judge_body["state"]
    assert result.verdict == "refuted"
    assert result.confidence == pytest.approx(0.86)
    assert result.escalated is False
    assert [source.url for source in result.sources] == [
        "https://www.indec.gob.ar/indec/web/Nivel4-Tema-3-5-31",
        "https://www.example-news.com.ar/economia/inflacion-noviembre-2026",
    ]
    assert "31,4%" in result.evidence
    assert "evidence" not in result.model_dump()


def test_evidence_judge_follows_configuration() -> None:
    assert isinstance(evidence_judge_for(Settings(perplexity_api_key=FAKE_KEY)), DeciderEvidenceJudge)
    assert isinstance(
        evidence_judge_for(Settings(typesafe_api_key="ts", triage_provider="decider")), DeciderEvidenceJudge
    )
    assert isinstance(evidence_judge_for(Settings(typesafe_api_key="ts", triage_provider="jev")), JevEvidenceJudge)


# ---------------------------------------------------------------- decider / jev


def test_decider_triage_posts_decisions_and_keeps_a_valid_span() -> None:
    request = _triage_request()
    recorder = Recorder(_ok(_decider_triage_payload(request)))

    async def run():
        async with recorder.client() as client:
            return await DeciderTriageProvider(FAKE_KEY, client=client).triage(request)

    decision = asyncio.run(run())
    sent = recorder.requests[0]
    assert str(sent.url) == "https://api.perplexity.ai/v1/decisions"
    assert sent.headers["authorization"] == f"Bearer {FAKE_KEY}"
    assert "x-api-key" not in sent.headers
    body = recorder.body()
    assert set(body) == {"model", "state", "questions"}
    assert body["model"] == "pplx-decider-v1.3"
    assert set(body["questions"]) == {Q_VERIFIABLE, Q_NUMERICAL, Q_NOISE, Q_CLARITY, Q_FALLACY, Q_CLAIM_SPAN}
    assert body["questions"][Q_CLAIM_SPAN]["type"] == "locate"
    assert decision.contains_verifiable_claim is True
    assert decision.numerical_or_temporal is True
    assert decision.noise is False
    assert decision.claim_span == CLAIM_TEXT
    assert decision.claim_span_start is not None
    assert body["state"][decision.claim_span_start : decision.claim_span_end] == CLAIM_TEXT


def test_decider_span_with_wrong_offsets_loses_offsets() -> None:
    request = _triage_request()
    payload = _decider_triage_payload(request)
    payload["answers"][Q_CLAIM_SPAN]["spans"][0].update({"start": 0, "end": 5})
    decision = DeciderTriageProvider(FAKE_KEY).parse_response(payload, state=triage_state(request))
    assert decision.claim_span == CLAIM_TEXT
    assert decision.claim_span_start is None
    assert decision.claim_span_end is None


def test_decider_custom_base_url() -> None:
    recorder = Recorder(_ok(_fixture("decider_evidence.json")))

    async def run():
        async with recorder.client() as client:
            judge = DeciderEvidenceJudge(FAKE_KEY, base_url="https://proxy.local/pplx/", client=client)
            return await judge.judge(_fact_request(), "snippets")

    asyncio.run(run())
    assert str(recorder.requests[0].url) == "https://proxy.local/pplx/v1/decisions"


def test_jev_triage_and_evidence_post_system_one() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if "verdict" in body["questions"]:
            return httpx.Response(200, json=_fixture("decider_evidence.json") | {"model": "jev-1.16.0"})
        return httpx.Response(200, json=_fixture("jev_triage.json"))

    recorder = Recorder(respond)

    async def run():
        async with recorder.client() as client:
            decision = await JevTriageProvider("ts-key", client=client).triage(_triage_request())
            verdict = await JevEvidenceJudge("ts-key", client=client).judge(_fact_request(), "snippets")
            return decision, verdict

    decision, verdict = asyncio.run(run())
    assert all(str(request.url) == "https://api.typesafe.ai/v1/systemone" for request in recorder.requests)
    assert recorder.requests[0].headers["authorization"] == "Bearer ts-key"
    assert recorder.body(0)["model"] == "jev-1.16.0"
    assert Q_CLAIM_SPAN not in recorder.body(0)["questions"]
    assert decision.contains_verifiable_claim is True
    assert verdict.verdict == "refuted"


# ---------------------------------------------------------------- chat


def _rewrite_request() -> RewriteRequest:
    return RewriteRequest(utterance_id="u1", text="Está en el dos por ciento.", window_text=f"[Ministro] {CLAIM_TEXT}")


def test_perplexity_chat_rewrite_and_escalation() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["model"] == "perplexity/fake-small":
            return httpx.Response(200, json=_fixture("orchestrator_rewrite.json"))
        return httpx.Response(200, json=_fixture("orchestrator_escalation.json"))

    recorder = Recorder(respond)

    async def run():
        async with recorder.client() as client:
            rewritten = await PerplexityRewriter(FAKE_KEY, "perplexity/fake-small", client=client).rewrite(
                _rewrite_request()
            )
            reviewed = await PerplexityEscalator(FAKE_KEY, "anthropic/fake-reasoning", client=client).escalate(
                EscalationRequest(utterance_id="u1", claim=CLAIM_TEXT, fast=_fast(), numerical_or_temporal=True)
            )
            return rewritten, reviewed

    rewritten, reviewed = asyncio.run(run())
    for request in recorder.requests:
        assert str(request.url) == "https://api.perplexity.ai/orchestrator/v1/chat/completions"
        assert request.headers["authorization"] == f"Bearer {FAKE_KEY}"
    rewrite_body = recorder.body(0)
    assert rewrite_body["messages"][0]["role"] == "system"
    assert "voseo" in rewrite_body["messages"][0]["content"]
    assert rewrite_body["max_tokens"] == 1024
    escalation_body = recorder.body(1)
    assert "31,4%" in escalation_body["messages"][1]["content"]
    assert "https://www.indec.gob.ar/" in escalation_body["messages"][1]["content"]
    assert rewritten == "La inflación anual en Argentina está en el dos por ciento."
    assert reviewed.verdict == "refuted"
    assert reviewed.escalated is True
    assert reviewed.explanation.startswith("El INDEC")
    assert [source.url for source in reviewed.sources] == ["https://www.indec.gob.ar/"]


def test_openai_rewrite_and_escalation() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["model"] == "small":
            return httpx.Response(200, json=_fixture("orchestrator_rewrite.json"))
        return httpx.Response(200, json=_fixture("orchestrator_escalation.json"))

    recorder = Recorder(respond)

    async def run():
        async with recorder.client() as client:
            rewritten = await OpenAIRewriter("sk-test", "small", client=client).rewrite(_rewrite_request())
            reviewed = await OpenAIEscalator("sk-test", "reasoning", client=client).escalate(
                EscalationRequest(utterance_id="u1", claim=CLAIM_TEXT, fast=_fast(), numerical_or_temporal=True)
            )
            return rewritten, reviewed

    rewritten, reviewed = asyncio.run(run())
    assert str(recorder.requests[0].url) == "https://api.openai.com/v1/chat/completions"
    assert recorder.requests[0].headers["authorization"] == "Bearer sk-test"
    assert "max_tokens" not in recorder.body(0)
    assert rewritten.startswith("La inflación")
    assert reviewed.verdict == "refuted"
    assert reviewed.sources == _fast().sources


def test_anthropic_rewrite_and_escalation_keep_sources_on_bad_json() -> None:
    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if body["model"] == "small":
            return httpx.Response(200, json=_fixture("anthropic_message.json"))
        message = _fixture("anthropic_message.json")
        message["content"] = [{"type": "text", "text": "Lo siento, no puedo responder en JSON."}]
        return httpx.Response(200, json=message)

    recorder = Recorder(respond)

    async def run():
        async with recorder.client() as client:
            rewritten = await AnthropicRewriter("sk-ant-test", "small", client=client).rewrite(_rewrite_request())
            reviewed = await AnthropicEscalator("sk-ant-test", "reasoning", client=client).escalate(
                EscalationRequest(utterance_id="u1", claim=CLAIM_TEXT, fast=_fast(), numerical_or_temporal=True)
            )
            return rewritten, reviewed

    rewritten, reviewed = asyncio.run(run())
    sent = recorder.requests[0]
    assert str(sent.url) == "https://api.anthropic.com/v1/messages"
    assert sent.headers["x-api-key"] == "sk-ant-test"
    assert sent.headers["anthropic-version"] == "2023-06-01"
    assert "authorization" not in sent.headers
    assert recorder.body(0)["max_tokens"] == 256
    assert rewritten == "La inflación anual en Argentina está en el dos por ciento."
    assert reviewed.verdict == "refuted"
    assert reviewed.escalated is True
    assert "no JSON" in reviewed.explanation
    assert reviewed.sources == _fast().sources


@pytest.mark.parametrize(
    ("provider", "missing"),
    [
        (lambda: PerplexityRewriter("", "m"), "PERPLEXITY_API_KEY"),
        (lambda: PerplexityRewriter(FAKE_KEY, ""), "REWRITE_MODEL"),
        (lambda: PerplexityEscalator("", "m"), "PERPLEXITY_API_KEY"),
        (lambda: PerplexityEscalator(FAKE_KEY, " "), "ESCALATION_MODEL"),
        (lambda: OpenAIRewriter("", "m"), "OPENAI_API_KEY"),
        (lambda: OpenAIEscalator("k", ""), "ESCALATION_MODEL"),
        (lambda: AnthropicRewriter("k", ""), "REWRITE_MODEL"),
        (lambda: AnthropicEscalator("", "m"), "ANTHROPIC_API_KEY"),
        (lambda: PerplexityFastSearch(""), "PERPLEXITY_API_KEY"),
        (lambda: DeciderEvidenceJudge(""), "PERPLEXITY_API_KEY"),
        (lambda: JevEvidenceJudge(""), "TYPESAFE_API_KEY"),
        (lambda: PerplexityFactChecker(Settings()), "PERPLEXITY_API_KEY"),
    ],
)
def test_missing_configuration_names_the_variable(provider: Callable[[], Any], missing: str) -> None:
    instance = provider()

    async def call() -> None:
        if hasattr(instance, "rewrite"):
            await instance.rewrite(_rewrite_request())
        elif hasattr(instance, "escalate"):
            await instance.escalate(
                EscalationRequest(utterance_id="u1", claim=CLAIM_TEXT, fast=_fast(), numerical_or_temporal=True)
            )
        elif isinstance(instance, PerplexityFactChecker):
            await instance.check(_fact_request())
        elif isinstance(instance, PerplexityFastSearch):
            await instance.search(CLAIM_TEXT)
        else:
            await instance.judge(_fact_request(), "snippets")

    with pytest.raises(ProviderNotConfigured) as caught:
        asyncio.run(call())
    assert caught.value.env_var == missing
    assert missing in str(caught.value)


# ---------------------------------------------------------------- failure paths


def _timeout(request: httpx.Request) -> httpx.Response:
    raise httpx.ReadTimeout("read timed out", request=request)


def _connect_error(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("connection refused", request=request)


FAILURES: dict[str, Callable[[httpx.Request], httpx.Response]] = {
    "timeout": _timeout,
    "connect": _connect_error,
    "401": lambda request: httpx.Response(401, json={"error": {"type": "invalid_api_key", "message": f"bad key {FAKE_KEY}"}}),
    "429": lambda request: httpx.Response(429, json={"error": {"type": "rate_limit_exceeded"}}),
    "500": lambda request: httpx.Response(500, text="internal error"),
    "malformed": lambda request: httpx.Response(200, text="{not json"),
    "not_object": lambda request: httpx.Response(200, json=["a", "b"]),
    "wrong_shape": lambda request: httpx.Response(200, json={"unexpected": True}),
}


def _calls(client: httpx.AsyncClient) -> dict[str, Callable[[], Any]]:
    escalation = EscalationRequest(utterance_id="u1", claim=CLAIM_TEXT, fast=_fast(), numerical_or_temporal=True)
    return {
        "search": lambda: PerplexityFastSearch(FAKE_KEY, client=client).search(CLAIM_TEXT),
        "decider_triage": lambda: DeciderTriageProvider(FAKE_KEY, client=client).triage(_triage_request()),
        "decider_evidence": lambda: DeciderEvidenceJudge(FAKE_KEY, client=client).judge(_fact_request(), "s"),
        "jev_triage": lambda: JevTriageProvider(FAKE_KEY, client=client).triage(_triage_request()),
        "jev_evidence": lambda: JevEvidenceJudge(FAKE_KEY, client=client).judge(_fact_request(), "s"),
        "perplexity_rewrite": lambda: PerplexityRewriter(FAKE_KEY, "m", client=client).rewrite(_rewrite_request()),
        "perplexity_escalation": lambda: PerplexityEscalator(FAKE_KEY, "m", client=client).escalate(escalation),
        "openai_rewrite": lambda: OpenAIRewriter(FAKE_KEY, "m", client=client).rewrite(_rewrite_request()),
        "openai_escalation": lambda: OpenAIEscalator(FAKE_KEY, "m", client=client).escalate(escalation),
        "anthropic_rewrite": lambda: AnthropicRewriter(FAKE_KEY, "m", client=client).rewrite(_rewrite_request()),
        "anthropic_escalation": lambda: AnthropicEscalator(FAKE_KEY, "m", client=client).escalate(escalation),
    }


CALL_NAMES = (
    "search",
    "decider_triage",
    "decider_evidence",
    "jev_triage",
    "jev_evidence",
    "perplexity_rewrite",
    "perplexity_escalation",
    "openai_rewrite",
    "openai_escalation",
    "anthropic_rewrite",
    "anthropic_escalation",
)


@pytest.mark.parametrize("failure", sorted(FAILURES))
@pytest.mark.parametrize("call", CALL_NAMES)
def test_transport_failures_become_provider_unavailable(call: str, failure: str) -> None:
    async def run() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(FAILURES[failure])) as client:
            await _calls(client)[call]()

    with pytest.raises(ProviderUnavailable) as caught:
        asyncio.run(run())
    message = str(caught.value)
    assert FAKE_KEY not in message
    assert "Bearer" not in message
    if failure in {"401", "429", "500"}:
        assert f"HTTP {failure}" in message


def test_shared_client_override_routes_providers_without_a_client() -> None:
    recorder = Recorder(_ok(_fixture("perplexity_search_fast.json")))
    with provider_http.override_transport(httpx.MockTransport(recorder)):
        asyncio.run(PerplexityFastSearch(FAKE_KEY).search(CLAIM_TEXT))
    assert len(recorder.requests) == 1


# ---------------------------------------------------------------- two-key lanes, end to end


def test_two_key_lanes_produce_a_fact_check_card_with_sources() -> None:
    settings = Settings(
        duckdb_path=":memory:",
        triage_provider="decider",
        factcheck_provider="perplexity",
        chat_provider="perplexity",
        perplexity_api_key=FAKE_KEY,
        rewrite_model="perplexity/fake-small",
        escalation_model="anthropic/fake-reasoning",
    )
    utterance = FixtureUtterance(
        kind="utterance",
        utterance_id="u1",
        speaker_id="speaker_0",
        speaker_label="Ministro",
        start_ms=0,
        end_ms=2500,
        text=CLAIM_TEXT,
    )

    def respond(request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"] == f"Bearer {FAKE_KEY}"
        assert request.url.host == "api.perplexity.ai"
        body = json.loads(request.content)
        if request.url.path == "/search":
            return httpx.Response(200, json=_fixture("perplexity_search_fast.json"))
        if request.url.path == "/v1/decisions":
            if "verdict" in body["questions"]:
                return httpx.Response(200, json=_fixture("decider_evidence.json"))
            return httpx.Response(200, json=_decider_triage_payload_for_state(body["state"]))
        if request.url.path == "/orchestrator/v1/chat/completions":
            if body["model"] == "perplexity/fake-small":
                return httpx.Response(200, json=_fixture("orchestrator_rewrite.json"))
            return httpx.Response(200, json=_fixture("orchestrator_escalation.json"))
        return httpx.Response(404, json={"error": "unexpected path"})

    recorder = Recorder(respond)
    lanes = build_live_lanes(settings)
    assert not isinstance(lanes.rewriter, PassthroughRewriter)
    services = LaneServices(
        triage=lanes.triage,
        rewriter=lanes.rewriter,
        factchecker=lanes.factchecker,
        escalator=lanes.escalator,
        embedder=lanes.embedder,
        judge=lanes.judge,
    )
    pipeline = Pipeline(settings, Ledger(":memory:"))

    with provider_http.override_transport(httpx.MockTransport(recorder)):
        messages = asyncio.run(pipeline.consume_utterance("s1", utterance, services))

    assert not [message for message in messages if isinstance(message, ErrorMessage)]
    paths = [request.url.path for request in recorder.requests]
    assert paths == [
        "/v1/decisions",
        "/orchestrator/v1/chat/completions",
        "/search",
        "/v1/decisions",
        "/orchestrator/v1/chat/completions",
    ]
    cards = [message for message in messages if isinstance(message, AlertCard)]
    assert len(cards) == 1
    card = cards[0]
    assert card.lane == "fact_check"
    assert card.kind == "fact_check"
    assert card.verdict == "refuted"
    assert card.escalated is True
    assert card.quote == CLAIM_TEXT
    assert card.standalone_claim == "La inflación anual en Argentina está en el dos por ciento."
    assert card.latency_ms is not None and card.latency_ms >= 0
    assert [source.url for source in card.sources] == [
        "https://www.indec.gob.ar/indec/web/Nivel4-Tema-3-5-31",
        "https://www.example-news.com.ar/economia/inflacion-noviembre-2026",
    ]
    assert card.explanation.startswith("El INDEC")


def test_two_key_lanes_survive_a_vendor_outage() -> None:
    settings = Settings(
        duckdb_path=":memory:",
        triage_provider="decider",
        factcheck_provider="perplexity",
        chat_provider="perplexity",
        perplexity_api_key=FAKE_KEY,
    )
    utterance = FixtureUtterance(
        kind="utterance",
        utterance_id="u1",
        speaker_id="speaker_0",
        speaker_label="Ministro",
        start_ms=0,
        end_ms=2500,
        text=CLAIM_TEXT,
    )
    lanes = build_live_lanes(settings)
    services = LaneServices(
        triage=lanes.triage,
        rewriter=lanes.rewriter,
        factchecker=lanes.factchecker,
        escalator=lanes.escalator,
        embedder=lanes.embedder,
        judge=lanes.judge,
    )
    pipeline = Pipeline(settings, Ledger(":memory:"))
    with provider_http.override_transport(httpx.MockTransport(lambda request: httpx.Response(503))):
        messages = asyncio.run(pipeline.consume_utterance("s1", utterance, services))
    errors = [message for message in messages if isinstance(message, ErrorMessage)]
    assert [error.code for error in errors] == ["provider_unavailable"]
    assert FAKE_KEY not in errors[0].message
