"""One turn, several checkable claims: extraction, guards, cap, and one card per claim.

No network: the chat adapters run against `httpx.MockTransport`, the live session runs
against the fake Scribe server from `live_harness`.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import httpx

from live_factcheck.config import Settings
from live_factcheck.fixtures import FixtureUtterance
from live_factcheck.guards import quote_verbatim
from live_factcheck.ledger import Ledger
from live_factcheck.normalize import normalize_claim
from live_factcheck.pipeline import LaneServices, Pipeline, select_claims
from live_factcheck.protocol import AlertCard
from live_factcheck.providers.anthropic_text import (
    AnthropicRewriter,
    build_extract_body,
    parse_claim_items,
)
from live_factcheck.providers.base import (
    ClaimItem,
    ClaimRewriter,
    ContradictionJudge,
    ContradictionRequest,
    ContradictionResult,
    FactChecker,
    FactCheckRequest,
    FactCheckResult,
    RewriteRequest,
    TriageDecision,
    TriageProvider,
    TriageRequest,
)
from live_factcheck.providers.embeddings import HashingEmbedder
from live_factcheck.providers.openai_text import OpenAIRewriter
from live_factcheck.providers.perplexity_chat import PerplexityRewriter
from live_harness import (
    API_KEY,
    TIMEOUT,
    Backend,
    FakeScribe,
    NoEscalation,
    PassRewriter,
    StubLanes,
    diarized,
    no_live_tasks,
    run,
)

TURN = "La inflación bajó al dos por ciento, la pobreza cayó diez puntos y creamos doscientos mil empleos este año."
Q_INFLATION = "La inflación bajó al dos por ciento"
Q_POVERTY = "la pobreza cayó diez puntos"
Q_JOBS = "creamos doscientos mil empleos este año"
S_INFLATION = "La inflación interanual en Argentina bajó al dos por ciento."
S_POVERTY = "La pobreza en Argentina cayó diez puntos porcentuales."
S_JOBS = "El Gobierno argentino creó doscientos mil empleos este año."

THREE = [
    ClaimItem(quote=Q_INFLATION, standalone_claim=S_INFLATION),
    ClaimItem(quote=Q_POVERTY, standalone_claim=S_POVERTY),
    ClaimItem(quote=Q_JOBS, standalone_claim=S_JOBS),
]


# -- parsing -----------------------------------------------------------------------


def test_parse_claim_items_reads_the_json_object_a_bare_list_and_a_fenced_reply() -> None:
    payload = {"claims": [{"quote": Q_INFLATION, "standalone_claim": S_INFLATION}, {"quote": Q_JOBS, "standalone_claim": S_JOBS}]}
    expected = [ClaimItem(quote=Q_INFLATION, standalone_claim=S_INFLATION), ClaimItem(quote=Q_JOBS, standalone_claim=S_JOBS)]
    assert parse_claim_items(json.dumps(payload, ensure_ascii=False)) == expected
    assert parse_claim_items(json.dumps(payload["claims"], ensure_ascii=False)) == expected
    assert parse_claim_items("```json\n" + json.dumps(payload, ensure_ascii=False) + "\n```") == expected
    assert parse_claim_items("Acá van:\n" + json.dumps(payload, ensure_ascii=False)) == expected


def test_parse_claim_items_drops_entries_without_a_claim_and_keeps_missing_quotes_as_none() -> None:
    reply = json.dumps(
        {
            "claims": [
                {"quote": Q_POVERTY, "standalone_claim": "  "},
                {"quote": Q_POVERTY},
                "texto suelto",
                {"standalone_claim": S_POVERTY},
                {"quote": 12, "standalone_claim": S_JOBS},
            ]
        }
    )
    assert parse_claim_items(reply) == [ClaimItem(standalone_claim=S_POVERTY), ClaimItem(standalone_claim=S_JOBS)]


def test_parse_claim_items_falls_back_on_plain_text_and_gives_nothing_on_broken_json() -> None:
    assert parse_claim_items(f'"{S_INFLATION}"') == [ClaimItem(standalone_claim=S_INFLATION)]
    assert parse_claim_items('{"claims": [{"quote": "La inflación', ) == []
    assert parse_claim_items('{"claims": "no"}') == []
    assert parse_claim_items('{"claims": []}') == []
    assert parse_claim_items("   ") == []


# -- selection: guard, dedupe, cap, fallback -----------------------------------------


def test_select_claims_keeps_only_verbatim_quotes() -> None:
    items = [
        ClaimItem(quote=Q_INFLATION, standalone_claim=S_INFLATION),
        # Paraphrased: not what the speaker said, so it never becomes a card quote.
        ClaimItem(quote="la pobreza bajó diez puntos", standalone_claim=S_POVERTY),
        # Case changed: the guard is case-sensitive.
        ClaimItem(quote=Q_JOBS.upper(), standalone_claim=S_JOBS),
        # Too short to be a quote.
        ClaimItem(quote="la pobreza", standalone_claim="La pobreza existe en Argentina."),
    ]
    selected = select_claims(items, TURN, claim_span=None, max_claims=4)
    assert [(claim.quote, claim.standalone_claim) for claim in selected] == [(Q_INFLATION, S_INFLATION)]


def test_select_claims_caps_and_dedupes_by_normalized_claim() -> None:
    duplicate = ClaimItem(quote=Q_POVERTY, standalone_claim=S_INFLATION.upper().rstrip("."))
    selected = select_claims([THREE[0], duplicate, THREE[1], THREE[2]], TURN, claim_span=None, max_claims=2)
    assert [claim.quote for claim in selected] == [Q_INFLATION, Q_POVERTY]
    assert [claim.normalized for claim in selected] == [normalize_claim(S_INFLATION), normalize_claim(S_POVERTY)]
    assert len(select_claims(THREE, TURN, claim_span=None, max_claims=0)) == 1


def test_select_claims_falls_back_to_one_claim_when_nothing_survives() -> None:
    span = "la pobreza cayó diez puntos"
    # Plain-text rewrite (no quote): the single-claim behavior, quoted by the triage span.
    plain = select_claims([ClaimItem(standalone_claim=S_POVERTY)], TURN, claim_span=span, max_claims=4)
    assert [(c.quote, c.standalone_claim) for c in plain] == [(span, S_POVERTY)]
    # Every quote paraphrased: keep the first rewrite, quote the whole turn without a span.
    bad = [ClaimItem(quote="dijo otra cosa distinta", standalone_claim=S_JOBS)]
    assert [(c.quote, c.standalone_claim) for c in select_claims(bad, TURN, claim_span=None, max_claims=4)] == [(TURN, S_JOBS)]
    # Nothing at all (empty list, invalid JSON, rewriter down): the raw turn. A span that is not verbatim is ignored.
    raw = select_claims([], TURN, claim_span="algo que nadie dijo nunca", max_claims=4)
    assert [(c.quote, c.standalone_claim) for c in raw] == [(TURN, TURN)]


# -- live adapters -------------------------------------------------------------------


def _request(max_claims: int = 3) -> RewriteRequest:
    return RewriteRequest(utterance_id="u1", text=TURN, window_text=f"Ministro: {TURN}", max_claims=max_claims)


def test_extract_body_asks_for_a_json_list_with_the_cap_in_rioplatense() -> None:
    body = build_extract_body(_request(3), "small")
    system = str(body["system"])
    assert '{"claims":[{"quote":"...","standalone_claim":"..."}]}' in system
    assert "como máximo 3 afirmaciones" in system
    assert "voseo" in system and "promesas" in system and "opiniones" in system
    assert "{max_claims}" not in system
    assert body["max_tokens"] == 256 + 192 * 3
    assert TURN in body["messages"][0]["content"]  # type: ignore[index]


def test_perplexity_and_openai_extract_bodies_keep_their_tuning() -> None:
    perplexity = PerplexityRewriter(API_KEY, "perplexity/fake-small").build_extract_body(_request(2))
    assert perplexity["reasoning_effort"] == "none" and perplexity["max_tokens"] == 1024
    assert perplexity["messages"][0]["role"] == "system"  # type: ignore[index]
    assert "como máximo 2 afirmaciones" in perplexity["messages"][0]["content"]  # type: ignore[index]
    openai = OpenAIRewriter("sk-test", "small").build_extract_body(_request(2))
    assert "max_tokens" not in openai and "reasoning_effort" not in openai


def _chat_reply(text: str) -> dict[str, Any]:
    return {"choices": [{"message": {"role": "assistant", "content": text}}]}


def test_chat_rewriters_parse_an_extract_reply_and_fall_back_on_plain_text() -> None:
    reply = json.dumps({"claims": [{"quote": Q_INFLATION, "standalone_claim": S_INFLATION}]}, ensure_ascii=False)
    replies = iter(
        [
            httpx.Response(200, json=_chat_reply(reply)),
            httpx.Response(200, json=_chat_reply(S_JOBS)),
            httpx.Response(200, json={"content": [{"type": "text", "text": reply}]}),
        ]
    )
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return next(replies)

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            structured = await PerplexityRewriter(API_KEY, "m", client=client).extract(_request())
            plain = await OpenAIRewriter("sk-test", "m", client=client).extract(_request())
            anthropic = await AnthropicRewriter("sk-ant-test", "m", client=client).extract(_request())
        assert structured == [ClaimItem(quote=Q_INFLATION, standalone_claim=S_INFLATION)]
        assert plain == [ClaimItem(standalone_claim=S_JOBS)]
        assert anthropic == structured

    asyncio.run(scenario())
    assert len(bodies) == 3
    assert "claims" in bodies[2]["system"]


def test_default_extract_wraps_rewrite_as_a_single_unquoted_claim() -> None:
    async def scenario() -> None:
        assert await PassRewriter().extract(_request()) == [ClaimItem(standalone_claim=TURN)]

    asyncio.run(scenario())


# -- pipeline with fake providers ----------------------------------------------------


class ClaimTriage(TriageProvider):
    async def triage(self, request: TriageRequest) -> TriageDecision:
        return TriageDecision(contains_verifiable_claim="inflación" in request.text or "empleos" in request.text)


class ListRewriter(ClaimRewriter):
    """Returns a fixed claim list per turn text; records every request."""

    def __init__(self, by_text: dict[str, list[ClaimItem]]) -> None:
        self.by_text = by_text
        self.requests: list[RewriteRequest] = []

    async def rewrite(self, request: RewriteRequest) -> str:
        raise AssertionError("the pipeline calls extract, not rewrite")

    async def extract(self, request: RewriteRequest) -> list[ClaimItem]:
        self.requests.append(request)
        return list(self.by_text.get(request.text, []))


class GateChecker(FactChecker):
    """Refutes every claim. A claim containing a held marker waits on its gate."""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.holds: dict[str, asyncio.Event] = {}
        self.active = 0
        self.peak = 0

    async def check(self, request: FactCheckRequest) -> FactCheckResult:
        self.calls.append(request.claim)
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            for marker, gate in self.holds.items():
                if marker in request.claim:
                    await gate.wait()
        finally:
            self.active -= 1
        return FactCheckResult(verdict="refuted", confidence=0.9, explanation=f"Revisado: {request.claim}")


class CountingJudge(ContradictionJudge):
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def judge(self, request: ContradictionRequest) -> ContradictionResult:
        self.calls.append((request.new_claim, request.prior_normalized_claim))
        return ContradictionResult(contradicts=True, confidence=0.9, explanation="Se contradice.")


def _services(rewriter: ClaimRewriter, checker: FactChecker, judge: ContradictionJudge | None = None) -> LaneServices:
    return LaneServices(
        triage=ClaimTriage(),
        rewriter=rewriter,
        factchecker=checker,
        escalator=NoEscalation(),
        embedder=HashingEmbedder(),
        judge=judge or CountingJudge(),
    )


def _turn(index: int, text: str, speaker: str = "speaker_0") -> FixtureUtterance:
    return FixtureUtterance(
        kind="utterance",
        utterance_id=f"u{index}",
        speaker_id=speaker,
        speaker_label="Ministro",
        start_ms=index * 20_000,
        end_ms=index * 20_000 + 5_000,
        text=text,
    )


def _fact_cards(messages: list[Any]) -> list[AlertCard]:
    return [m for m in messages if isinstance(m, AlertCard) and m.lane == "fact_check"]


def test_replay_path_emits_one_card_per_claim_in_order_and_stores_each_claim() -> None:
    async def scenario() -> None:
        rewriter, checker, judge = ListRewriter({TURN: THREE}), GateChecker(), CountingJudge()
        pipeline = Pipeline(Settings(duckdb_path=":memory:"), Ledger(":memory:"))
        messages = await pipeline.consume_utterance("s1", _turn(0, TURN), _services(rewriter, checker, judge))
        cards = _fact_cards(messages)
        assert [(c.quote, c.standalone_claim) for c in cards] == [(Q_INFLATION, S_INFLATION), (Q_POVERTY, S_POVERTY), (Q_JOBS, S_JOBS)]
        assert all(quote_verbatim(c.quote, TURN) and c.utterance_id == "u0" for c in cards)
        assert len({c.alert_id for c in cards}) == 3
        assert checker.calls == [S_INFLATION, S_POVERTY, S_JOBS]
        assert len(rewriter.requests) == 1 and rewriter.requests[0].max_claims == 4
        stored = pipeline.ledger.claims_for_speaker("s1", "speaker_0")
        assert sorted(c.claim_id for c in stored) == ["s1:u0", "s1:u0#2", "s1:u0#3"]
        assert {c.verbatim_quote for c in stored} == {Q_INFLATION, Q_POVERTY, Q_JOBS}
        # Sibling claims of one turn are never judged against each other.
        assert judge.calls == []
        for claim in (S_INFLATION, S_POVERTY, S_JOBS):
            assert pipeline.ledger.get_cached(normalize_claim(claim)) is not None

    asyncio.run(scenario())


def test_cap_setting_limits_cards_and_reaches_the_rewriter() -> None:
    async def scenario() -> None:
        rewriter, checker = ListRewriter({TURN: THREE}), GateChecker()
        pipeline = Pipeline(Settings(duckdb_path=":memory:", max_claims_per_turn=2), Ledger(":memory:"))
        messages = await pipeline.consume_utterance("s1", _turn(0, TURN), _services(rewriter, checker))
        assert [c.quote for c in _fact_cards(messages)] == [Q_INFLATION, Q_POVERTY]
        assert rewriter.requests[0].max_claims == 2

    asyncio.run(scenario())


def test_triage_rejected_turn_makes_no_rewriter_call() -> None:
    async def scenario() -> None:
        rewriter = ListRewriter({})
        pipeline = Pipeline(Settings(duckdb_path=":memory:"), Ledger(":memory:"))
        messages = await pipeline.consume_utterance("s1", _turn(0, "Buenas noches a todos y gracias por venir."), _services(rewriter, GateChecker()))
        assert rewriter.requests == [] and _fact_cards(messages) == []

    asyncio.run(scenario())


def test_claims_across_turns_hit_the_cache_and_share_in_flight_checks() -> None:
    async def scenario() -> None:
        later = "Lo repito: la inflación bajó al dos por ciento y la desocupación es la más baja en años."
        repeat = [
            ClaimItem(quote="la inflación bajó al dos por ciento", standalone_claim=S_INFLATION),
            ClaimItem(quote="la desocupación es la más baja en años", standalone_claim="La desocupación en Argentina es la más baja en años."),
        ]
        rewriter, checker = ListRewriter({TURN: THREE, later: repeat}), GateChecker()
        gate = checker.holds["inflación"] = asyncio.Event()
        pipeline = Pipeline(Settings(duckdb_path=":memory:"), Ledger(":memory:"))
        services = _services(rewriter, checker)
        out: list[Any] = []
        starts = [await pipeline.begin_utterance("s1", turn, services) for turn in (_turn(0, TURN), _turn(1, later))]
        jobs = [asyncio.create_task(pipeline.run_fact_check(s.fact, services, out.append)) for s in starts if s.fact]
        await asyncio.wait_for(_until(lambda: "inflación" in " ".join(checker.calls) and len(pipeline._inflight) >= 1), TIMEOUT)
        for _ in range(50):
            await asyncio.sleep(0)
        # The inflation claim of turn u1 waits on u0's search instead of starting its own.
        assert checker.calls.count(S_INFLATION) == 1
        gate.set()
        await asyncio.wait_for(asyncio.gather(*jobs), TIMEOUT)
        cards = _fact_cards(out)
        assert sorted((c.utterance_id, c.quote) for c in cards) == sorted(
            [("u0", Q_INFLATION), ("u0", Q_POVERTY), ("u0", Q_JOBS), ("u1", repeat[0].quote), ("u1", repeat[1].quote)]
        )
        assert checker.calls.count(S_INFLATION) == 1 and len(checker.calls) == 4

        # A third turn later: every claim is in the cache, so no search at all.
        again = await pipeline.consume_utterance("s1", _turn(2, TURN), services)
        assert len(_fact_cards(again)) == 3 and len(checker.calls) == 4
        assert not pipeline._inflight

    asyncio.run(scenario())


def test_live_claims_run_concurrently_within_the_concurrency_bound() -> None:
    async def scenario() -> None:
        rewriter, checker = ListRewriter({TURN: THREE}), GateChecker()
        gate = asyncio.Event()
        for marker in ("inflación", "pobreza", "empleos"):
            checker.holds[marker] = gate
        pipeline = Pipeline(Settings(duckdb_path=":memory:", factcheck_concurrency=2), Ledger(":memory:"))
        services = _services(rewriter, checker)
        out: list[Any] = []
        start = await pipeline.begin_utterance("s1", _turn(0, TURN), services)
        assert start.fact is not None
        job = asyncio.create_task(pipeline.run_fact_check(start.fact, services, out.append))
        await asyncio.wait_for(_until(lambda: checker.active == 2), TIMEOUT)
        for _ in range(50):
            await asyncio.sleep(0)
        assert checker.active == 2  # the third claim waits for a slot
        gate.set()
        await asyncio.wait_for(job, TIMEOUT)
        assert checker.peak == 2 and len(_fact_cards(out)) == 3

    asyncio.run(scenario())


async def _until(predicate: Callable[[], bool]) -> None:
    while not predicate():
        await asyncio.sleep(0.001)


# -- live session over the WebSocket -------------------------------------------------


def test_live_session_sends_one_card_per_claim() -> None:
    async def scenario() -> None:
        rewriter, checker = ListRewriter({TURN: THREE}), GateChecker()
        lanes = StubLanes(triage=ClaimTriage(), rewriter=rewriter, factchecker=checker, judge=CountingJudge())
        settings = Settings(duckdb_path=":memory:", asr_provider="elevenlabs", elevenlabs_api_key=API_KEY)
        async with FakeScribe() as scribe, Backend(scribe.provider, lanes, settings) as backend:
            client = await backend.client()
            await client.start_live()
            await scribe.send(diarized(0, TURN))
            frames: list[dict[str, Any]] = []
            while len([f for f in frames if f["type"] == "alert.card"]) < 3:
                frames.append(await client.recv())
            cards = [f for f in frames if f["type"] == "alert.card"]
            assert {c["quote"] for c in cards} == {Q_INFLATION, Q_POVERTY, Q_JOBS}
            assert {c["standalone_claim"] for c in cards} == {S_INFLATION, S_POVERTY, S_JOBS}
            assert {c["lane"] for c in cards} == {"fact_check"} and len({c["alert_id"] for c in cards}) == 3
            assert len({c["utterance_id"] for c in cards}) == 1
            delta_at = next(i for i, f in enumerate(frames) if f["type"] == "transcript.delta" and f["is_final"])
            assert all(frames.index(c) > delta_at for c in cards)
            assert not [f for f in frames if f["type"] == "error"]
            assert len(rewriter.requests) == 1
            await client.stop()
            await client.close()
        await no_live_tasks()

    run(scenario)
