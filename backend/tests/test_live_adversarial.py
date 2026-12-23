"""Adversarial live-session checks using only local fake upstreams."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx

from live_factcheck.config import Settings
from live_factcheck.fixtures import FixtureUtterance
from live_factcheck.ledger import Ledger
from live_factcheck.pipeline import LaneServices, Pipeline
from live_factcheck.protocol import AlertCard, ErrorMessage
from live_factcheck.providers import http as provider_http
from live_factcheck.providers.base import (
    ClaimRewriter,
    ContradictionJudge,
    ContradictionRequest,
    ContradictionResult,
    EscalationRequest,
    Escalator,
    FactCheckRequest,
    FactCheckResult,
    FactChecker,
    RewriteRequest,
    TriageDecision,
    TriageProvider,
    TriageRequest,
)
from live_factcheck.providers.embeddings import HashingEmbedder
from live_factcheck.providers.factory import build_live_lanes
from live_factcheck.providers.anthropic_text import clean_rewrite, parse_escalation_text
from live_factcheck.taxonomy import Q_CLAIM_SPAN
from live_harness import (
    API_KEY,
    CLAIM_TEXT,
    Backend,
    FakeScribe,
    diarized,
    no_live_tasks,
    partial,
    run,
    wait_for,
)


HTTP_FIXTURES = Path(__file__).parent / "http_fixtures"
PPLX_KEY = "pplx-test-not-a-real-key-0000"


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((HTTP_FIXTURES / name).read_text(encoding="utf-8"))


def _decider_triage(state: str) -> dict[str, Any]:
    payload = _fixture("decider_triage.json")
    offset = state.index(CLAIM_TEXT)
    payload["answers"][Q_CLAIM_SPAN]["spans"][0].update(
        {"start": offset, "end": offset + len(CLAIM_TEXT), "text": CLAIM_TEXT}
    )
    return payload


def test_live_app_sends_audio_transcript_fact_card_merge_and_stops_cleanly() -> None:
    settings = Settings(
        duckdb_path=":memory:",
        asr_provider="elevenlabs",
        elevenlabs_api_key=API_KEY,
        triage_provider="decider",
        factcheck_provider="perplexity",
        chat_provider="perplexity",
        perplexity_api_key=PPLX_KEY,
        rewrite_model="perplexity/fake-small",
        escalation_model="anthropic/fake-reasoning",
    )

    def respond(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        if request.url.path == "/search":
            payload = _fixture("perplexity_search_fast.json")
        elif request.url.path == "/v1/decisions":
            payload = (
                _fixture("decider_evidence.json")
                if "verdict" in body["questions"]
                else _decider_triage(body["state"])
            )
        elif request.url.path == "/orchestrator/v1/chat/completions":
            payload = _fixture(
                "orchestrator_rewrite.json"
                if body["model"] == "perplexity/fake-small"
                else "orchestrator_escalation.json"
            )
        else:
            return httpx.Response(404, json={"error": "unexpected path"})
        return httpx.Response(200, json=payload)

    transport = httpx.MockTransport(respond)
    lanes = build_live_lanes(settings)

    async def scenario() -> None:
        with provider_http.override_transport(transport):
            async with FakeScribe() as scribe:
                async with Backend(scribe.provider, lanes=lanes, settings=settings) as backend:
                    client = await backend.client()
                    status = await client.start_live()
                    assert status["state"] == "listening"
                    await client.audio(1)
                    ack = await client.recv_until(lambda frame: frame["type"] == "audio.ack")
                    assert ack["accepted_bytes"] == 320

                    await scribe.send(partial("La inflación anual está"))
                    partial_frame = await client.recv_until(
                        lambda frame: frame["type"] == "transcript.delta" and not frame["is_final"]
                    )
                    assert partial_frame["text"] == "La inflación anual está"

                    await scribe.send({"message_type": "committed_transcript", "segment_index": 1, "text": CLAIM_TEXT})
                    await scribe.send(diarized(1, CLAIM_TEXT))
                    final = await client.recv_until(
                        lambda frame: frame["type"] == "transcript.delta" and frame["is_final"]
                    )
                    assert final["text"] == CLAIM_TEXT
                    assert final["utterance_id"] == "segment-1"
                    card = await client.recv_until(lambda frame: frame.get("kind") == "fact_check")
                    assert card["lane"] == "fact_check"
                    assert card["verdict"] == "refuted"
                    assert card["sources"]
                    assert card["standalone_claim"] == "La inflación anual en Argentina está en el dos por ciento."
                    assert isinstance(card["latency_ms"], int)

                    await scribe.send(
                        {"message_type": "speakers_merged", "from_speaker_id": "speaker_1", "to_speaker_id": "speaker_0"}
                    )
                    merged = await client.recv_until(lambda frame: frame["type"] == "speakers.merged")
                    assert merged["merges"][0]["from_speaker_id"] == "speaker_1"
                    assert merged["merges"][0]["to_speaker_id"] == "speaker_0"

                    await client.stop()
                    assert scribe.closed.is_set()
                    await client.close()
                await no_live_tasks()

    run(scenario)


def test_pytest_settings_ignore_a_filled_cwd_dotenv(tmp_path: Path, monkeypatch: Any) -> None:
    (tmp_path / ".env").write_text(
        "PERPLEXITY_API_KEY=temporary-test-only\nTRIAGE_PROVIDER=decider\n", encoding="utf-8"
    )
    monkeypatch.chdir(tmp_path)
    settings = Settings()
    assert settings.perplexity_api_key == ""
    assert settings.triage_provider == "mock"


def test_rewriter_strips_a_markdown_fence_from_a_model_reply() -> None:
    assert clean_rewrite("```text\nLa inflación anual es del dos por ciento.\n```") == (
        "La inflación anual es del dos por ciento."
    )


def test_escalation_parser_accepts_fenced_json_and_reasoning_prose() -> None:
    fallback = FactCheckResult(verdict="refuted", confidence=0.8, explanation="rápida")
    parsed = parse_escalation_text(
        "Analicé el texto. Aquí está el resultado:\n```json\n"
        '{"verdict":"supported","confidence":0.91,"explanation":"La fuente lo confirma."}'
        "\n```",
        fallback,
    )
    assert parsed.verdict == "supported"
    assert parsed.escalated is True
    assert parsed.explanation == "La fuente lo confirma."


class _GateFactChecker(FactChecker):
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def check(self, request: FactCheckRequest) -> FactCheckResult:
        self.started.set()
        await self.release.wait()
        return FactCheckResult(verdict="refuted", confidence=0.9, explanation="falsa")


class _ClaimTriage(TriageProvider):
    async def triage(self, request: TriageRequest) -> TriageDecision:
        return TriageDecision(contains_verifiable_claim="inflación" in request.text)


class _PassRewriter(ClaimRewriter):
    async def rewrite(self, request: RewriteRequest) -> str:
        return request.text


class _NoEscalation(Escalator):
    async def escalate(self, request: EscalationRequest) -> FactCheckResult:
        raise AssertionError("refuted fast verdict should not escalate")


class _NoContradictions(ContradictionJudge):
    async def judge(self, request: ContradictionRequest) -> ContradictionResult:
        return ContradictionResult(contradicts=False, confidence=0.0, explanation="")


def test_scribe_delta_after_merge_uses_canonical_speaker_while_worker_is_busy() -> None:
    gate_checker = _GateFactChecker()

    class GatedLanes:
        triage = _ClaimTriage()
        rewriter = _PassRewriter()
        factchecker = gate_checker
        escalator = _NoEscalation()
        embedder = HashingEmbedder()
        judge = _NoContradictions()

    async def scenario() -> None:
        async with FakeScribe() as scribe:
            async with Backend(
                scribe.provider,
                lanes=GatedLanes(),  # type: ignore[arg-type]
                settings=Settings(duckdb_path=":memory:", asr_provider="elevenlabs", elevenlabs_api_key=API_KEY),
            ) as backend:
                client = await backend.client()
                await client.start_live()
                await client.audio(1)
                await client.recv_until(lambda frame: frame["type"] == "audio.ack")

                await scribe.send(diarized(1, CLAIM_TEXT, speaker="speaker_1"))
                await wait_for(gate_checker.started)
                await scribe.send(
                    {"message_type": "speakers_merged", "from_speaker_id": "speaker_1", "to_speaker_id": "speaker_0"}
                )
                await scribe.send(diarized(2, "Otra intervención después de la fusión.", speaker="speaker_1", start=2.0))
                after_merge = await client.recv_until(
                    lambda frame: frame["type"] == "transcript.delta" and frame["utterance_id"] == "segment-2"
                )
                gate_checker.release.set()
                assert after_merge["speaker_id"] == "speaker_0"
                await client.stop()
                await client.close()
            await no_live_tasks()

    run(scenario)


class _ExplodingFactChecker(FactChecker):
    async def check(self, request: FactCheckRequest) -> FactCheckResult:
        raise RuntimeError("unexpected decoder failure")


def test_unexpected_lane_exception_is_reported_as_lane_failure_and_does_not_escape() -> None:
    settings = Settings(duckdb_path=":memory:")
    services = LaneServices(
        triage=_ClaimTriage(),
        rewriter=_PassRewriter(),
        factchecker=_ExplodingFactChecker(),
        escalator=_NoEscalation(),
        embedder=HashingEmbedder(),
        judge=_NoContradictions(),
    )
    pipeline = Pipeline(settings, Ledger(":memory:"))
    event = FixtureUtterance(
        kind="utterance",
        utterance_id="u1",
        speaker_id="speaker_0",
        speaker_label="Ministro",
        start_ms=0,
        end_ms=1000,
        text=CLAIM_TEXT,
    )

    async def consume() -> list[Any]:
        return await pipeline.consume_utterance("s1", event, services)

    messages = asyncio.run(consume())
    errors = [message for message in messages if isinstance(message, ErrorMessage)]
    assert [error.code for error in errors] == ["provider_unavailable"]
    assert "factcheck" in errors[0].message
    assert not [message for message in messages if isinstance(message, AlertCard)]
