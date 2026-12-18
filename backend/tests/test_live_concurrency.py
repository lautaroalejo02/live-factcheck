"""Live fact-checks run concurrently; triage, rhetoric and ordering stay serial.

Everything is local: the fake Scribe server and stub lanes from `live_harness`. Waits
are on events or on a state predicate with a timeout, never on a fixed sleep.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Any

from live_factcheck.config import Settings
from live_factcheck.fixtures import FixtureUtterance
from live_factcheck.ledger import Ledger
from live_factcheck.normalize import normalize_claim
from live_factcheck.pipeline import LaneServices, Pipeline
from live_factcheck.protocol import AlertCard
from live_factcheck.providers.base import (
    ClaimRewriter,
    ContradictionJudge,
    ContradictionRequest,
    ContradictionResult,
    FactChecker,
    FactCheckRequest,
    FactCheckResult,
    FallacyHit,
    RewriteRequest,
    TriageDecision,
    TriageProvider,
    TriageRequest,
)
from live_factcheck.providers.embeddings import HashingEmbedder
from live_harness import (
    API_KEY,
    CLAIM_TEXT,
    TIMEOUT,
    Backend,
    Client,
    FakeScribe,
    NoEscalation,
    PassRewriter,
    StubLanes,
    diarized,
    no_live_tasks,
    run,
)

VETE = "El señor es de la casta política y defiende sus privilegios, además la inflación es un invento."
CLAIM_B = "La inflación interanual está en el veinte por ciento, la más alta de la historia."
CLAIM_X = "La inflación interanual está en el treinta por ciento, la más alta de la historia."


def claim(tag: str) -> str:
    return f"La inflación interanual de {tag} está en el dos por ciento, la más baja de la historia."


def settings(concurrency: int = 3) -> Settings:
    return Settings(
        duckdb_path=":memory:",
        asr_provider="elevenlabs",
        elevenlabs_api_key=API_KEY,
        factcheck_concurrency=concurrency,
    )


async def until(predicate: Callable[[], bool]) -> None:
    async def poll() -> None:
        while not predicate():
            await asyncio.sleep(0.001)

    await asyncio.wait_for(poll(), TIMEOUT)


async def settle(turns: int = 50) -> None:
    """Let every ready task run. Loop turns, not wall-clock time."""

    for _ in range(turns):
        await asyncio.sleep(0)


# -- stub lanes ----------------------------------------------------------------------


class TagTriage(TriageProvider):
    """A claim when the text says `inflación`; a fallacy card when it says `casta`."""

    def __init__(self) -> None:
        self.calls = 0

    async def triage(self, request: TriageRequest) -> TriageDecision:
        self.calls += 1
        fallacies = []
        if "casta" in request.text:
            fallacies = [FallacyHit(label="ad_hominem", confidence=0.9, quote=request.text)]
        return TriageDecision(contains_verifiable_claim="inflación" in request.text, fallacies=fallacies)


class HoldChecker(FactChecker):
    """Refutes every claim. Claims containing a held marker wait on that marker's gate."""

    def __init__(self) -> None:
        self.holds: dict[str, asyncio.Event] = {}
        self.calls: list[str] = []
        self.active = 0
        self.peak = 0
        self.cancelled: list[str] = []

    def hold(self, marker: str) -> asyncio.Event:
        gate = self.holds[marker] = asyncio.Event()
        return gate

    async def check(self, request: FactCheckRequest) -> FactCheckResult:
        self.calls.append(request.claim)
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            for marker, gate in self.holds.items():
                if marker in request.claim:
                    await gate.wait()
        except asyncio.CancelledError:
            self.cancelled.append(request.claim)
            raise
        finally:
            self.active -= 1
        return FactCheckResult(verdict="refuted", confidence=0.9, explanation="Otro valor.")

    def started(self, marker: str) -> bool:
        return any(marker in call for call in self.calls)


class CountingRewriter(ClaimRewriter):
    def __init__(self) -> None:
        self.calls = 0

    async def rewrite(self, request: RewriteRequest) -> str:
        self.calls += 1
        return request.text


class AlwaysContradicts(ContradictionJudge):
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []

    async def judge(self, request: ContradictionRequest) -> ContradictionResult:
        self.calls.append((request.new_claim, request.prior_normalized_claim))
        return ContradictionResult(contradicts=True, confidence=0.9, explanation="Se contradice.")


class BoomEmbedder(HashingEmbedder):
    async def embed(self, text: str) -> list[float]:
        if "boom" in text:
            raise RuntimeError("embedder exploded")
        return await super().embed(text)


def lanes(**overrides: Any) -> StubLanes:
    base: dict[str, Any] = {
        "triage": TagTriage(),
        "rewriter": PassRewriter(),
        "factchecker": HoldChecker(),
        "escalator": NoEscalation(),
        "judge": AlwaysContradicts(),
    }
    base.update(overrides)
    return StubLanes(**base)


class Frames:
    """Reads frames off a client and keeps them, so ordering can be asserted afterwards."""

    def __init__(self, client: Client) -> None:
        self.client = client
        self.seen: list[dict[str, Any]] = []

    async def until(self, predicate: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        while True:
            frame = await self.client.recv()
            self.seen.append(frame)
            if predicate(frame):
                return frame

    def index(self, predicate: Callable[[dict[str, Any]], bool]) -> int:
        return next(i for i, frame in enumerate(self.seen) if predicate(frame))

    def assert_cards_follow_their_delta(self) -> None:
        for position, frame in enumerate(self.seen):
            if frame["type"] != "alert.card":
                continue
            delta_at = self.index(
                lambda f: f["type"] == "transcript.delta" and f["is_final"] and f["utterance_id"] == frame["utterance_id"]
            )
            assert delta_at < position, f"card for {frame['utterance_id']} arrived before its transcript delta"


def is_card(kind_lane: str, utterance_id: str) -> Callable[[dict[str, Any]], bool]:
    return lambda frame: (
        frame["type"] == "alert.card" and frame["lane"] == kind_lane and frame["utterance_id"] == utterance_id
    )


# -- tests ---------------------------------------------------------------------------


def test_a_slow_fact_check_does_not_delay_the_next_turns_cards() -> None:
    async def scenario() -> None:
        checker = HoldChecker()
        gate = checker.hold("de uno")
        async with FakeScribe() as scribe, Backend(scribe.provider, lanes(factchecker=checker), settings()) as backend:
            client = await backend.client()
            frames = Frames(client)
            await client.start_live()
            await scribe.send(diarized(0, claim("uno")))
            await until(lambda: checker.started("de uno"))
            # Turn 0's fact-check is parked. Turn 1 must still get triage, its
            # rhetoric card and its own fact card.
            await scribe.send(diarized(1, VETE, start=20.0))
            await frames.until(is_card("rhetoric", "segment-1"))
            await frames.until(is_card("fact_check", "segment-1"))
            assert not checker.holds["de uno"].is_set()
            assert not any(f.get("utterance_id") == "segment-0" and f["type"] == "alert.card" for f in frames.seen)

            gate.set()
            await frames.until(is_card("fact_check", "segment-0"))
            frames.assert_cards_follow_their_delta()
            await client.stop()
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_at_most_the_configured_number_of_fact_checks_run_at_once() -> None:
    async def scenario() -> None:
        checker = HoldChecker()
        triage = TagTriage()
        gate = checker.hold("inflación")
        async with FakeScribe() as scribe, Backend(
            scribe.provider, lanes(factchecker=checker, triage=triage), settings(concurrency=2)
        ) as backend:
            client = await backend.client()
            frames = Frames(client)
            await client.start_live()
            for index, tag in enumerate(["uno", "dos", "tres", "cuatro", "cinco"]):
                await scribe.send(diarized(index, claim(tag), start=1.0 + 20 * index))
            await until(lambda: triage.calls == 5)
            await until(lambda: checker.active == 2)
            await settle()  # a third job would have started by now if the cap leaked
            assert checker.active == 2 and len(checker.calls) == 2

            gate.set()
            for index in range(5):
                await frames.until(is_card("fact_check", f"segment-{index}"))
            assert checker.peak == 2
            assert len(checker.calls) == 5
            frames.assert_cards_follow_their_delta()
            await client.stop()
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_the_default_cap_is_three() -> None:
    assert Settings(duckdb_path=":memory:").factcheck_concurrency == 3

    async def scenario() -> None:
        checker = HoldChecker()
        triage = TagTriage()
        gate = checker.hold("inflación")
        async with FakeScribe() as scribe, Backend(
            scribe.provider, lanes(factchecker=checker, triage=triage), settings()
        ) as backend:
            client = await backend.client()
            frames = Frames(client)
            await client.start_live()
            for index, tag in enumerate(["uno", "dos", "tres", "cuatro"]):
                await scribe.send(diarized(index, claim(tag), start=1.0 + 20 * index))
            await until(lambda: triage.calls == 4)
            await until(lambda: checker.active == 3)
            await settle()
            assert checker.active == 3
            gate.set()
            await frames.until(is_card("fact_check", "segment-3"))
            assert checker.peak == 3
            await client.stop()
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_a_merge_during_a_fact_check_leaves_the_claim_under_the_canonical_speaker() -> None:
    async def scenario() -> None:
        checker = HoldChecker()
        judge = AlwaysContradicts()
        gate = checker.hold("veinte")
        async with FakeScribe() as scribe, Backend(
            scribe.provider, lanes(factchecker=checker, judge=judge), settings()
        ) as backend:
            ledger: Ledger = backend._server.config.app.state.ledger  # type: ignore[union-attr]
            client = await backend.client()
            frames = Frames(client)
            await client.start_live()
            await scribe.send(diarized(0, CLAIM_TEXT, speaker="speaker_0"))
            first = await frames.until(is_card("fact_check", "segment-0"))
            session_id = first["session_id"]
            await scribe.send(diarized(1, CLAIM_B, speaker="speaker_1", start=20.0))
            await until(lambda: checker.started("veinte"))
            await scribe.send(
                {"message_type": "speakers_merged", "from_speaker_id": "speaker_1", "to_speaker_id": "speaker_0"}
            )
            await frames.until(lambda f: f["type"] == "speakers.merged")
            assert judge.calls == []  # nothing stored for speaker_1 yet, so no recheck work

            gate.set()
            fact = await frames.until(is_card("fact_check", "segment-1"))
            contradiction = await frames.until(is_card("contradiction", "segment-1"))
            assert fact["speaker_id"] == "speaker_0"
            assert contradiction["speaker_id"] == "speaker_0"
            assert contradiction["related_utterance_id"] == "segment-0"
            stored = ledger.get_claim(f"{session_id}:segment-1")
            assert stored is not None and stored.speaker_id == "speaker_0"
            merged_at = frames.index(lambda f: f["type"] == "speakers.merged")
            assert merged_at < frames.index(is_card("contradiction", "segment-1"))
            frames.assert_cards_follow_their_delta()
            await client.stop()
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_the_merge_recheck_and_a_claim_finishing_after_the_merge_both_find_their_contradiction() -> None:
    async def scenario() -> None:
        checker = HoldChecker()
        judge = AlwaysContradicts()
        gate = checker.hold("treinta")
        async with FakeScribe() as scribe, Backend(
            scribe.provider, lanes(factchecker=checker, judge=judge), settings()
        ) as backend:
            ledger: Ledger = backend._server.config.app.state.ledger  # type: ignore[union-attr]
            client = await backend.client()
            frames = Frames(client)
            await client.start_live()
            await scribe.send(diarized(0, CLAIM_TEXT, speaker="speaker_0"))
            first = await frames.until(is_card("fact_check", "segment-0"))
            session_id = first["session_id"]
            await scribe.send(diarized(1, CLAIM_B, speaker="speaker_1", start=20.0))
            await frames.until(is_card("fact_check", "segment-1"))  # stored under speaker_1, no neighbor yet
            await scribe.send(diarized(2, CLAIM_X, speaker="speaker_1", start=40.0))
            await until(lambda: checker.started("treinta"))
            await scribe.send(
                {"message_type": "speakers_merged", "from_speaker_id": "speaker_1", "to_speaker_id": "speaker_0"}
            )

            # The recheck moves segment-1 under speaker_0 and finds it contradicts segment-0.
            recheck = await frames.until(is_card("contradiction", "segment-1"))
            assert recheck["related_utterance_id"] == "segment-0"
            assert recheck["speaker_id"] == "speaker_0"
            assert frames.index(lambda f: f["type"] == "speakers.merged") < frames.index(is_card("contradiction", "segment-1"))

            # Segment-2 finishes after the merge, is stored as speaker_0 and searches speaker_0's claims.
            gate.set()
            late = await frames.until(is_card("contradiction", "segment-2"))
            assert late["speaker_id"] == "speaker_0"
            assert late["related_utterance_id"] in {"segment-0", "segment-1"}
            stored = ledger.get_claim(f"{session_id}:segment-2")
            assert stored is not None and stored.speaker_id == "speaker_0"
            assert not [f for f in frames.seen if f["type"] == "error"]
            await client.stop()
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_two_identical_claims_in_flight_pay_for_one_search() -> None:
    async def scenario() -> None:
        checker = HoldChecker()
        rewriter = CountingRewriter()
        gate = checker.hold("inflación")
        async with FakeScribe() as scribe, Backend(
            scribe.provider, lanes(factchecker=checker, rewriter=rewriter), settings()
        ) as backend:
            client = await backend.client()
            frames = Frames(client)
            await client.start_live()
            await scribe.send(diarized(0, CLAIM_TEXT, speaker="speaker_0"))
            await until(lambda: len(checker.calls) == 1)
            # Same claim again, different punctuation: same normalized key.
            await scribe.send(diarized(1, CLAIM_TEXT.replace(",", "").rstrip("."), speaker="speaker_1", start=20.0))
            await until(lambda: rewriter.calls == 2)
            await settle()
            assert len(checker.calls) == 1

            gate.set()
            await frames.until(is_card("fact_check", "segment-0"))
            await frames.until(is_card("fact_check", "segment-1"))
            assert len(checker.calls) == 1
            await client.stop()
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_pipeline_shares_one_check_between_identical_claims_and_caches_it() -> None:
    async def scenario() -> None:
        checker = HoldChecker()
        gate = checker.hold("inflación")
        services = LaneServices(
            triage=TagTriage(),
            rewriter=PassRewriter(),
            factchecker=checker,
            escalator=NoEscalation(),
            embedder=HashingEmbedder(),
            judge=AlwaysContradicts(),
        )
        pipeline = Pipeline(Settings(duckdb_path=":memory:"), Ledger(":memory:"))
        out: list[Any] = []

        def utterance(index: int, text: str) -> FixtureUtterance:
            return FixtureUtterance(
                kind="utterance",
                utterance_id=f"u{index}",
                speaker_id="speaker_0",
                speaker_label="Ministro",
                start_ms=index * 20_000,
                end_ms=index * 20_000 + 5_000,
                text=text,
            )

        turns = [await pipeline.begin_utterance("s1", utterance(i, text), services) for i, text in enumerate([CLAIM_TEXT, CLAIM_TEXT])]
        jobs = [asyncio.create_task(pipeline.run_fact_check(turn.fact, services, out.append)) for turn in turns if turn.fact]
        await until(lambda: len(checker.calls) == 1)
        await settle()
        assert len(pipeline._inflight) == 1
        gate.set()
        await asyncio.wait_for(asyncio.gather(*jobs), TIMEOUT)
        cards = [m for m in out if isinstance(m, AlertCard) and m.lane == "fact_check"]
        assert sorted(card.utterance_id for card in cards) == ["u0", "u1"]
        assert len(checker.calls) == 1
        assert not pipeline._inflight and not pipeline._pairs_judging
        assert pipeline.ledger.get_cached(normalize_claim(CLAIM_TEXT)) is not None

    run(scenario)


def test_stop_cancels_in_flight_fact_checks_and_leaks_no_tasks() -> None:
    async def scenario() -> None:
        checker = HoldChecker()
        checker.hold("inflación")  # never released
        async with FakeScribe() as scribe, Backend(
            scribe.provider, lanes(factchecker=checker), settings(concurrency=2)
        ) as backend:
            client = await backend.client()
            await client.start_live()
            for index, tag in enumerate(["uno", "dos", "tres"]):  # two running, one waiting for a slot
                await scribe.send(diarized(index, claim(tag), start=1.0 + 20 * index))
            await until(lambda: checker.active == 2)
            await client.stop()
            await no_live_tasks(connected=True)
            assert sorted(checker.cancelled) == sorted(checker.calls) and len(checker.cancelled) == 2
            assert checker.active == 0
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_client_disconnect_cancels_in_flight_fact_checks() -> None:
    async def scenario() -> None:
        checker = HoldChecker()
        checker.hold("inflación")
        async with FakeScribe() as scribe, Backend(scribe.provider, lanes(factchecker=checker), settings()) as backend:
            client = await backend.client()
            await client.start_live()
            await scribe.send(diarized(0, CLAIM_TEXT))
            await until(lambda: checker.active == 1)
            await client.close()
            await until(lambda: len(checker.cancelled) == 1)
            await no_live_tasks()

    run(scenario)


def test_an_unexpected_exception_in_one_fact_check_does_not_affect_other_turns() -> None:
    async def scenario() -> None:
        checker = HoldChecker()
        async with FakeScribe() as scribe, Backend(
            scribe.provider, lanes(factchecker=checker, embedder=BoomEmbedder()), settings()
        ) as backend:
            client = await backend.client()
            frames = Frames(client)
            await client.start_live()
            await scribe.send(diarized(0, "La inflación del boom está en el dos por ciento, un récord histórico."))
            error = await frames.until(lambda f: f["type"] == "error")
            assert error["code"] == "internal_error"
            await scribe.send(diarized(1, claim("después"), start=20.0))
            await frames.until(is_card("fact_check", "segment-1"))
            # The failed turn's own fact card went out before its job died, and it is not repeated.
            assert len([f for f in frames.seen if f["type"] == "error"]) == 1
            await client.stop()
            await client.close()
        await no_live_tasks()

    run(scenario)
