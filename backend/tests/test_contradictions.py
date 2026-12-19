"""Track D: semantic embedders, the Decider contradiction judge, the embedding-space
guard on the ledger, and cross-session retrieval by stable speaker key.

Every HTTP call goes through `httpx.MockTransport` with hand-written bodies in
`tests/http_fixtures/` shaped like the vendor docs cited in the adapters.
"""

from __future__ import annotations

import asyncio
import base64
import json
import math
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import duckdb
import httpx
import pytest

from live_factcheck.config import Settings
from live_factcheck.fixtures import FixtureMerge, FixtureUtterance
from live_factcheck.ledger import Ledger, StoredClaim
from live_factcheck.pipeline import LaneServices, Pipeline
from live_factcheck.protocol import AlertCard, ServerMessage
from live_factcheck.providers.base import (
    ClaimRewriter,
    ContradictionRequest,
    EmbeddingProvider,
    EscalationRequest,
    Escalator,
    FactChecker,
    FactCheckRequest,
    FactCheckResult,
    ProviderNotConfigured,
    ProviderUnavailable,
    RewriteRequest,
    TriageDecision,
    TriageProvider,
    TriageRequest,
)
from live_factcheck.providers.contradiction import (
    CONTRADICTION_INSTRUCTIONS,
    Q_CONTRADICTION,
    DeciderContradictionJudge,
    contradiction_state,
)
from live_factcheck.providers.embeddings import (
    LOCAL_MIN_COSINE,
    PERPLEXITY_MIN_COSINE,
    HashingEmbedder,
    LocalEmbedder,
    PerplexityEmbedder,
    embedding_space,
)
from live_factcheck.providers.factory import (
    UnconfiguredContradictionJudge,
    build_live_lanes,
    contradiction_judge_for,
    embedder_for,
)
from live_factcheck.taxonomy import RETRIEVAL_MIN_COSINE

FIXTURES = Path(__file__).parent / "http_fixtures"
FAKE_KEY = "pplx-test-not-a-real-key-0000"


def _fixture(name: str) -> dict[str, Any]:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class Recorder:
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


# ---------------------------------------------------------------- Perplexity embedder


def test_perplexity_embedder_request_and_int8_parse() -> None:
    payload = _fixture("perplexity_embeddings.json")
    recorder = Recorder(_ok(payload))
    embedder = PerplexityEmbedder(FAKE_KEY, client=recorder.client())

    vector = asyncio.run(embedder.embed("la pobreza bajo a la mitad"))

    request = recorder.requests[0]
    assert str(request.url) == "https://api.perplexity.ai/v1/embeddings"
    assert request.headers["authorization"] == f"Bearer {FAKE_KEY}"
    assert recorder.body() == {
        "model": "pplx-embed-v2-context-0.6b",
        "input": "la pobreza bajo a la mitad",
        "encoding_format": "base64_int8",
        "input_type": "query",
    }
    raw = base64.b64decode(payload["data"][0]["embedding"])
    signed = [byte - 256 if byte > 127 else byte for byte in raw]
    norm = math.sqrt(sum(value * value for value in signed))
    assert len(vector) == embedder.dim == 1024
    assert vector[0] == pytest.approx(signed[0] / norm)
    assert vector[5] == pytest.approx(signed[5] / norm)
    assert any(value < 0 for value in vector)
    assert math.sqrt(sum(value * value for value in vector)) == pytest.approx(1.0)
    assert embedding_space(embedder) == "perplexity/pplx-embed-v2-context-0.6b/1024"
    assert embedder.min_cosine == PERPLEXITY_MIN_COSINE


def test_perplexity_embedder_options_and_float_lists() -> None:
    embedder = PerplexityEmbedder(FAKE_KEY, "pplx-embed-v1-0.6b", dimensions=8, base_url="https://proxy.local/")
    body = embedder.build_request("x")
    assert body == {"model": "pplx-embed-v1-0.6b", "input": "x", "encoding_format": "base64_int8", "dimensions": 8}
    assert embedder.url == "https://proxy.local/v1/embeddings"
    vector = embedder.parse_response({"data": [{"index": 0, "embedding": [3, 0, 0, 4, 0, 0, 0, 0]}]})
    assert vector[:4] == pytest.approx([0.6, 0.0, 0.0, 0.8])


@pytest.mark.parametrize(
    "payload",
    [
        {"data": []},
        {"data": [{"index": 0}]},
        {"data": [{"index": 0, "embedding": "%%% not base64 %%%"}]},
        # The right encoding, the wrong length: must never reach the ledger.
        {"data": [{"index": 0, "embedding": base64.b64encode(bytes(range(1, 17))).decode()}]},
        {"data": [{"index": 0, "embedding": base64.b64encode(bytes(1024)).decode()}]},
        {"unexpected": True},
    ],
)
def test_perplexity_embedder_rejects_bad_payloads(payload: dict[str, Any]) -> None:
    with pytest.raises(ProviderUnavailable):
        PerplexityEmbedder(FAKE_KEY).parse_response(payload)


def test_perplexity_embedder_needs_the_key_and_maps_transport_errors() -> None:
    with pytest.raises(ProviderNotConfigured) as caught:
        asyncio.run(PerplexityEmbedder("").embed("x"))
    assert caught.value.env_var == "PERPLEXITY_API_KEY"

    recorder = Recorder(lambda request: httpx.Response(401, json={"error": {"message": f"bad key {FAKE_KEY}"}}))
    with pytest.raises(ProviderUnavailable) as failed:
        asyncio.run(PerplexityEmbedder(FAKE_KEY, client=recorder.client()).embed("x"))
    assert FAKE_KEY not in str(failed.value)


# ---------------------------------------------------------------- local embedder


class FakeTextEmbedding:
    instances: list["FakeTextEmbedding"] = []

    def __init__(self, model_name: str, cache_dir: str | None = None) -> None:
        self.model_name = model_name
        self.cache_dir = cache_dir
        FakeTextEmbedding.instances.append(self)

    def embed(self, documents: list[str]):  # type: ignore[no-untyped-def]
        for _text in documents:
            yield [3.0, 4.0] + [0.0] * 382


def test_local_embedder_is_lazy_and_runs_the_model_in_a_thread() -> None:
    FakeTextEmbedding.instances.clear()
    embedder = LocalEmbedder(model_factory=FakeTextEmbedding, cache_dir="/tmp/models")
    assert FakeTextEmbedding.instances == []
    assert embedder.dim == 384
    assert embedder.space == "local/sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2/384"
    assert embedder.min_cosine == LOCAL_MIN_COSINE

    first = asyncio.run(embedder.embed("hola"))
    asyncio.run(embedder.embed("chau"))
    assert len(FakeTextEmbedding.instances) == 1
    assert FakeTextEmbedding.instances[0].cache_dir == "/tmp/models"
    assert first[:2] == pytest.approx([0.6, 0.8])


def test_local_embedder_without_fastembed_degrades(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "fastembed", None)
    with pytest.raises(ProviderUnavailable) as caught:
        asyncio.run(LocalEmbedder().embed("hola"))
    assert "fastembed" in str(caught.value)


def test_factory_selects_embedders_and_never_imports_fastembed_unasked() -> None:
    sys.modules.pop("fastembed", None)
    lanes = build_live_lanes(Settings())
    assert isinstance(lanes.embedder, HashingEmbedder)
    assert lanes.embedder.min_cosine == RETRIEVAL_MIN_COSINE
    assert isinstance(lanes.judge, UnconfiguredContradictionJudge)

    perplexity = embedder_for(Settings(embedding_provider="perplexity", perplexity_api_key=FAKE_KEY))
    assert isinstance(perplexity, PerplexityEmbedder)
    assert perplexity.model == "pplx-embed-v2-context-0.6b"
    local = embedder_for(Settings(embedding_provider="local", embedding_min_cosine=0.6))
    assert isinstance(local, LocalEmbedder)
    assert local.min_cosine == 0.6
    assert "fastembed" not in sys.modules

    judge = contradiction_judge_for(Settings(contradiction_provider="decider", decider_model="pplx-decider-flash-v1.3"))
    assert isinstance(judge, DeciderContradictionJudge)
    assert judge.model == "pplx-decider-flash-v1.3"
    judge = contradiction_judge_for(Settings(contradiction_provider="decider", contradiction_model="m2"))
    assert isinstance(judge, DeciderContradictionJudge) and judge.model == "m2"


# ---------------------------------------------------------------- Decider judge


def _contradiction_request(**overrides: Any) -> ContradictionRequest:
    base: dict[str, Any] = {
        "new_utterance_id": "u9",
        "new_claim": "hoy hay mas pobres que cuando asumimos",
        "new_quote": "Hoy hay más pobres que cuando asumimos, eso es así.",
        "prior_claim_id": "s:u2",
        "prior_normalized_claim": "bajamos la pobreza a la mitad",
        "prior_quote": "Nosotros bajamos la pobreza a la mitad, a la mitad.",
    }
    base.update(overrides)
    return ContradictionRequest(**base)


def test_decider_judge_request_keeps_the_decisions_body_and_both_sides() -> None:
    recorder = Recorder(_ok(_fixture("decider_contradiction_yes.json")))
    judge = DeciderContradictionJudge(FAKE_KEY, client=recorder.client())

    result = asyncio.run(judge.judge(_contradiction_request()))

    request = recorder.requests[0]
    assert str(request.url) == "https://api.perplexity.ai/v1/decisions"
    assert request.headers["authorization"] == f"Bearer {FAKE_KEY}"
    body = recorder.body()
    assert set(body) == {"model", "state", "questions"}
    assert body["model"] == "pplx-decider-v1.3"
    state = body["state"]
    assert "Nosotros bajamos la pobreza a la mitad, a la mitad." in state
    assert "Hoy hay más pobres que cuando asumimos, eso es así." in state
    assert "bajamos la pobreza a la mitad" in state
    assert "hoy hay mas pobres que cuando asumimos" in state
    assert state.index("anterior") < state.index("nueva")
    question = body["questions"][Q_CONTRADICTION]
    assert question["type"] == "noul"
    assert set(question["criteria"]) == {"true", "false"}
    # The legitimate-change rule is part of the question itself.
    assert "otro año" in question["instructions"]
    assert "período" in question["instructions"]
    assert "no una contradicción" in question["instructions"]

    assert result.contradicts is True
    assert result.confidence == pytest.approx(0.88)
    assert "88 %" in result.explanation


def test_decider_judge_parser_no_and_malformed() -> None:
    judge = DeciderContradictionJudge(FAKE_KEY)
    no = judge.parse_response(_fixture("decider_contradiction_no.json"))
    assert no.contradicts is False
    assert no.confidence == pytest.approx(0.08)
    for payload in ({"answers": {}}, {"answers": {Q_CONTRADICTION: {"noul": "yes"}}}, {"x": 1}):
        with pytest.raises(ProviderUnavailable):
            judge.parse_response(payload)
    with pytest.raises(ProviderNotConfigured) as caught:
        asyncio.run(DeciderContradictionJudge("").judge(_contradiction_request()))
    assert caught.value.env_var == "PERPLEXITY_API_KEY"


def test_state_names_the_earlier_session_date_when_known() -> None:
    assert "dicha antes en esta sesión" in contradiction_state(_contradiction_request())
    dated = contradiction_state(_contradiction_request(prior_said_on="2026-03-01"))
    assert "dicha el 2026-03-01" in dated


# ---------------------------------------------------------------- pipeline, end to end


class ConceptEmbedder(EmbeddingProvider):
    """A stand-in for a semantic model: claims about the same thing map to the same axis,
    whatever words they use. Shares no vocabulary assumption with the hashing embedder."""

    CONCEPTS = (
        ("pobre", "pobreza"),
        ("inflaci",),
        ("ruta", "rutas", "autopista"),
    )

    def __init__(self) -> None:
        self.dim = len(self.CONCEPTS) + 1
        self.space = "fake-semantic/4"
        self.min_cosine = 0.5
        self.calls = 0

    async def embed(self, text: str) -> list[float]:
        self.calls += 1
        vector = [0.0] * self.dim
        for index, words in enumerate(self.CONCEPTS):
            if any(word in text for word in words):
                vector[index] = 1.0
        if not any(vector):
            vector[-1] = 1.0
        norm = math.sqrt(sum(value * value for value in vector))
        return [value / norm for value in vector]


class ClaimTriage(TriageProvider):
    async def triage(self, request: TriageRequest) -> TriageDecision:
        return TriageDecision(contains_verifiable_claim=True, numerical_or_temporal=False)


class Passthrough(ClaimRewriter):
    async def rewrite(self, request: RewriteRequest) -> str:
        return request.text


class Unsure(FactChecker):
    async def check(self, request: FactCheckRequest) -> FactCheckResult:
        return FactCheckResult(verdict="uncertain", confidence=0.1, explanation="sin datos")


class KeepFast(Escalator):
    async def escalate(self, request: EscalationRequest) -> FactCheckResult:
        return request.fast


def _services(embedder: EmbeddingProvider, judge: Any) -> LaneServices:
    return LaneServices(
        triage=ClaimTriage(),
        rewriter=Passthrough(),
        factchecker=Unsure(),
        escalator=KeepFast(),
        embedder=embedder,
        judge=judge,
    )


def _turn(utterance_id: str, speaker: str, start_s: int, text: str) -> FixtureUtterance:
    return FixtureUtterance(
        kind="utterance",
        utterance_id=utterance_id,
        speaker_id=speaker,
        speaker_label="Candidata",
        start_ms=start_s * 1000,
        end_ms=start_s * 1000 + 4000,
        text=text,
    )


async def _run(pipeline: Pipeline, session: str, services: LaneServices, events: list[Any]) -> list[ServerMessage]:
    out: list[ServerMessage] = []
    for event in events:
        if isinstance(event, FixtureMerge):
            out.extend(await pipeline.consume_merge(session, event, services))
        else:
            out.extend(await pipeline.consume_utterance(session, event, services))
    return out


def _contradictions(messages: list[ServerMessage]) -> list[AlertCard]:
    return [m for m in messages if isinstance(m, AlertCard) and m.kind == "possible_contradiction"]


PRIOR = "Nosotros bajamos la pobreza a la mitad en estos años."
PARAPHRASE = "Hoy hay muchos más pobres que cuando llegamos al gobierno."


def test_paraphrased_contradiction_is_found_with_a_semantic_embedder() -> None:
    recorder = Recorder(_ok(_fixture("decider_contradiction_yes.json")))
    judge = DeciderContradictionJudge(FAKE_KEY, client=recorder.client())
    pipeline = Pipeline(Settings(), Ledger(":memory:"))
    events = [
        _turn("u1", "speaker_0", 0, PRIOR),
        _turn("u2", "speaker_0", 10, "Las rutas nacionales están todas pavimentadas."),
        _turn("u3", "speaker_0", 20, PARAPHRASE),
    ]

    messages = asyncio.run(_run(pipeline, "s1", _services(ConceptEmbedder(), judge), events))

    cards = _contradictions(messages)
    assert len(cards) == 1
    card = cards[0]
    assert card.quote == PARAPHRASE
    assert card.related_quote == PRIOR
    assert card.related_utterance_id == "u1"
    assert card.confidence == pytest.approx(0.88)
    # Only the one neighbor above the floor was judged; the unrelated road claim was not.
    assert len(recorder.requests) == 1
    state = recorder.body()["state"]
    assert PRIOR in state and PARAPHRASE in state


def test_the_same_paraphrase_is_invisible_to_the_lexical_baseline() -> None:
    recorder = Recorder(_ok(_fixture("decider_contradiction_yes.json")))
    judge = DeciderContradictionJudge(FAKE_KEY, client=recorder.client())
    hashing = HashingEmbedder()
    left = asyncio.run(hashing.embed(PRIOR))
    right = asyncio.run(hashing.embed(PARAPHRASE))
    assert sum(a * b for a, b in zip(left, right, strict=True)) < RETRIEVAL_MIN_COSINE

    pipeline = Pipeline(Settings(), Ledger(":memory:"))
    events = [_turn("u1", "speaker_0", 0, PRIOR), _turn("u3", "speaker_0", 20, PARAPHRASE)]
    messages = asyncio.run(_run(pipeline, "s1", _services(hashing, judge), events))
    assert _contradictions(messages) == []
    assert recorder.requests == []


def test_a_number_that_changed_with_the_period_emits_nothing() -> None:
    recorder = Recorder(_ok(_fixture("decider_contradiction_no.json")))
    judge = DeciderContradictionJudge(FAKE_KEY, client=recorder.client())
    pipeline = Pipeline(Settings(), Ledger(":memory:"))
    events = [
        _turn("u1", "speaker_0", 0, "En 2023 la inflación anual fue del 211 por ciento."),
        _turn("u2", "speaker_0", 30, "Este año la inflación anual va a cerrar cerca del 30 por ciento."),
    ]

    messages = asyncio.run(_run(pipeline, "s1", _services(ConceptEmbedder(), judge), events))

    assert _contradictions(messages) == []
    assert not [m for m in messages if m.type == "error"]
    # The pair was close enough to judge, and the judge was told about periods.
    assert len(recorder.requests) == 1
    body = recorder.body()
    assert "211 por ciento" in body["state"] and "30 por ciento" in body["state"]
    assert body["questions"][Q_CONTRADICTION]["instructions"] == CONTRADICTION_INSTRUCTIONS


def test_merge_recheck_finds_a_paraphrase_across_split_speakers() -> None:
    recorder = Recorder(_ok(_fixture("decider_contradiction_yes.json")))
    judge = DeciderContradictionJudge(FAKE_KEY, client=recorder.client())
    pipeline = Pipeline(Settings(), Ledger(":memory:"))
    events = [
        _turn("u1", "speaker_0", 0, PRIOR),
        _turn("u3", "speaker_4", 20, PARAPHRASE),
    ]
    services = _services(ConceptEmbedder(), judge)
    before = asyncio.run(_run(pipeline, "s1", services, events))
    assert _contradictions(before) == []
    assert recorder.requests == []

    merge = FixtureMerge(kind="speakers_merged", from_speaker_id="speaker_4", to_speaker_id="speaker_0")
    after = asyncio.run(_run(pipeline, "s1", services, [merge]))
    cards = _contradictions(after)
    assert len(cards) == 1
    assert cards[0].speaker_id == "speaker_0"
    assert after[0].type == "speakers.merged"


def test_embedder_outage_keeps_the_fact_card_and_skips_the_ledger() -> None:
    recorder = Recorder(lambda request: httpx.Response(503, json={"error": "down"}))
    embedder = PerplexityEmbedder(FAKE_KEY, client=recorder.client())
    pipeline = Pipeline(Settings(factcheck_min_confidence=0.0), Ledger(":memory:"))
    messages = asyncio.run(
        _run(pipeline, "s1", _services(embedder, UnconfiguredContradictionJudge()), [_turn("u1", "speaker_0", 0, PRIOR)])
    )
    kinds = [m.kind if isinstance(m, AlertCard) else m.type for m in messages]
    assert "fact_check" in kinds
    errors = [m for m in messages if m.type == "error"]
    assert len(errors) == 1 and errors[0].code == "provider_unavailable"
    assert pipeline.ledger.get_claim("s1:u1") is None


# ---------------------------------------------------------------- embedding-space guard


def _claim(claim_id: str, session: str, speaker: str, embedding: list[float], space: str | None) -> StoredClaim:
    return StoredClaim(
        claim_id=claim_id,
        session_id=session,
        speaker_id=speaker,
        normalized_claim=f"claim {claim_id}",
        verbatim_quote=f"Quote for claim {claim_id}.",
        start_ms=int(claim_id[-1]),
        end_ms=int(claim_id[-1]) + 1,
        utterance_id=f"u{claim_id[-1]}",
        embedding=embedding,
        embedding_space=space,
    )


def test_vectors_from_another_embedder_are_never_ranked_together() -> None:
    ledger = Ledger(":memory:")
    same = [1.0, 0.0, 0.0, 0.0]
    ledger.add_claim(_claim("c1", "s", "speaker_0", same, "model-a/4"))
    ledger.add_claim(_claim("c2", "s", "speaker_0", same, "model-b/4"))  # same dim, other model
    ledger.add_claim(_claim("c3", "s", "speaker_0", [1.0] + [0.0] * 63, "hashing/64"))
    ledger.add_claim(_claim("c4", "s", "speaker_0", same, None))  # written before tagging
    ledger.add_claim(_claim("c5", "s", "speaker_0", same, "model-a/4"))

    found = ledger.nearest_in_space("s", "speaker_0", same, "model-a/4", exclude_claim_id="c5")
    assert [claim.claim_id for _score, claim in found] == ["c1"]
    assert found[0][1].embedding_space == "model-a/4"
    # `nearest` keeps its old semantics: no space filter.
    legacy = ledger.nearest("s", "speaker_0", same, exclude_claim_id="c5")
    assert {claim.claim_id for _score, claim in legacy} == {"c1", "c2", "c4"}
    ledger.close()


def test_reusing_a_session_id_with_another_embedder_does_not_mix_vectors() -> None:
    ledger = Ledger(":memory:")
    first = Pipeline(Settings(), ledger)
    yes = Recorder(_ok(_fixture("decider_contradiction_yes.json")))
    judge = DeciderContradictionJudge(FAKE_KEY, client=yes.client())
    older_model = ConceptEmbedder()
    older_model.space = "fake-semantic-v0/4"  # same dimension, a different model
    asyncio.run(_run(first, "reused", _services(older_model, judge), [_turn("u1", "speaker_0", 0, PRIOR)]))

    second = Pipeline(Settings(), ledger)
    messages = asyncio.run(
        _run(second, "reused", _services(ConceptEmbedder(), judge), [_turn("u3", "speaker_0", 20, PARAPHRASE)])
    )
    assert _contradictions(messages) == []
    assert yes.requests == []
    assert ledger.get_claim("reused:u3").embedding_space == "fake-semantic/4"  # type: ignore[union-attr]
    ledger.close()


def test_a_ledger_file_from_before_spaces_opens_and_its_rows_are_quarantined(tmp_path: Path) -> None:
    path = tmp_path / "old.duckdb"
    con = duckdb.connect(str(path))
    con.execute(
        """
        CREATE TABLE speaker_claims (
          claim_id VARCHAR PRIMARY KEY, session_id VARCHAR NOT NULL, speaker_id VARCHAR NOT NULL,
          normalized_claim VARCHAR NOT NULL, verbatim_quote VARCHAR NOT NULL, start_ms INTEGER NOT NULL,
          end_ms INTEGER NOT NULL, utterance_id VARCHAR NOT NULL, embedding_json VARCHAR NOT NULL,
          created_at TIMESTAMP NOT NULL
        )
        """
    )
    con.execute(
        "INSERT INTO speaker_claims VALUES ('old:u1', 'old', 'speaker_0', 'x', 'An old quote here.', 0, 1, 'u1', ?, now())",
        [json.dumps([1.0] + [0.0] * 63)],
    )
    con.close()

    ledger = Ledger(str(path))
    old = ledger.get_claim("old:u1")
    assert old is not None and old.embedding_space is None and old.created_at is not None
    vector = asyncio.run(HashingEmbedder().embed("x"))
    assert ledger.nearest_in_space("old", "speaker_0", vector, "hashing/64", exclude_claim_id="none") == []
    ledger.close()


# ---------------------------------------------------------------- cross-session retrieval


def test_earlier_sessions_are_searched_only_with_a_stable_speaker_key() -> None:
    ledger = Ledger(":memory:")
    vector = [0.0, 1.0, 0.0, 0.0]
    ledger.add_claim(_claim("a1", "debate-marzo", "speaker_2", vector, "model-a/4"))
    ledger.add_claim(_claim("a2", "debate-marzo", "speaker_5", vector, "model-a/4"))  # someone else
    ledger.add_claim(_claim("a3", "debate-marzo", "speaker_2", vector, "model-b/4"))  # other embedder
    ledger.add_claim(_claim("b1", "entrevista-abril", "speaker_0", vector, "model-a/4"))
    ledger.add_claim(_claim("n1", "now", "speaker_1", vector, "model-a/4"))

    # No key anywhere: nothing crosses sessions.
    assert ledger.speaker_key("now", "speaker_1") is None
    assert ledger.nearest_in_earlier_sessions(None, vector, "model-a/4", exclude_session_id="now") == []

    ledger.set_speaker_key("debate-marzo", "speaker_2", "candidata-x")
    ledger.set_speaker_key("debate-marzo", "speaker_5", "candidato-y")
    ledger.set_speaker_key("now", "speaker_1", "candidata-x")
    key = ledger.speaker_key("now", "speaker_1")
    assert key == "candidata-x"

    found = ledger.nearest_in_earlier_sessions(key, vector, "model-a/4", exclude_session_id="now")
    assert [claim.claim_id for _score, claim in found] == ["a1"]
    earlier = found[0][1]
    assert earlier.session_id == "debate-marzo"
    assert earlier.created_at is not None and earlier.created_at.tzinfo is not None
    assert ledger.nearest_in_earlier_sessions("nadie", vector, "model-a/4", exclude_session_id="now") == []
    assert ledger.nearest_in_earlier_sessions(key, vector, None, exclude_session_id="now") == []

    # A speaker bound to the key before a diarization merge still contributes after it.
    ledger.set_speaker_key("entrevista-abril", "speaker_7", "candidata-x")
    ledger.merge_speaker("entrevista-abril", "speaker_7", "speaker_0")
    found = ledger.nearest_in_earlier_sessions(key, vector, "model-a/4", exclude_session_id="now")
    assert {claim.claim_id for _score, claim in found} == {"a1", "b1"}
    assert ledger.speaker_key("entrevista-abril", "speaker_0") == "candidata-x"

    ledger.set_speaker_key("debate-marzo", "speaker_2", "")
    found = ledger.nearest_in_earlier_sessions(key, vector, "model-a/4", exclude_session_id="now")
    assert [claim.claim_id for _score, claim in found] == ["b1"]
    ledger.close()
