import base64

from fastapi.testclient import TestClient

from live_factcheck.config import Settings
from live_factcheck.fixtures import Fixture, FixtureUtterance, load_fixture
from live_factcheck.guards import quote_verbatim
from live_factcheck.ledger import Ledger
from live_factcheck.main import create_app
from live_factcheck.pipeline import LaneServices, Pipeline, services_for_fixture
from live_factcheck.protocol import AlertCard, ServerMessage, SourceLink
from live_factcheck.providers.embeddings import HashingEmbedder
from live_factcheck.providers.mock import (
    FactGold,
    FallacyHit,
    MockContradictionJudge,
    MockEscalator,
    MockFactChecker,
    MockRewriter,
    MockTriageProvider,
    UtteranceGold,
)


def test_sample_replay_over_websocket() -> None:
    app = create_app(Settings(duckdb_path=":memory:"))
    with TestClient(app) as client:
        with client.websocket_connect("/ws/session") as socket:
            hello = socket.receive_json()
            assert hello["type"] == "session.status"
            assert hello["state"] == "idle"
            socket.send_json({"type": "replay.start", "fixture": "sample_debate", "pace": "instant"})
            events: list[dict] = []
            while True:
                event = socket.receive_json()
                events.append(event)
                if event["type"] == "session.status" and event["state"] == "stopped":
                    break
            socket.send_json({"type": "nope"})
            invalid = socket.receive_json()
            assert invalid["type"] == "error"
            assert invalid["code"] == "invalid_message"

    alerts = [event for event in events if event["type"] == "alert.card"]
    lanes = {alert["lane"] for alert in alerts}
    kinds = {alert["kind"] for alert in alerts}
    assert lanes == {"fact_check", "rhetoric", "contradiction"}
    assert {"fact_check", "fallacy", "dodged_question", "possible_contradiction"} <= kinds

    transcript = "\n".join(event["text"] for event in events if event["type"] == "transcript.delta")
    assert "unicornio" in transcript
    for alert in alerts:
        assert quote_verbatim(alert["quote"], transcript)
        if alert.get("related_quote"):
            assert quote_verbatim(alert["related_quote"], transcript)
        assert "unicornio" not in alert["quote"]

    inflation = next(alert for alert in alerts if "dos por ciento" in alert["quote"] and alert["lane"] == "fact_check")
    assert inflation["escalated"] is True
    assert inflation["verdict"] == "refuted"
    assert inflation["sources"][0]["url"] == "https://www.indec.gob.ar/"
    assert inflation["standalone_claim"].startswith("La inflación interanual")
    assert isinstance(inflation["latency_ms"], int)
    assert inflation["latency_ms"] >= 0

    merge_at = next(index for index, event in enumerate(events) if event["type"] == "speakers.merged")
    contradiction_at = next(
        index for index, event in enumerate(events) if event.get("kind") == "possible_contradiction"
    )
    assert contradiction_at > merge_at
    merge = events[merge_at]
    assert merge["merges"][0]["from_speaker_id"] == "speaker_3"
    assert merge["merges"][0]["to_speaker_id"] == "speaker_1"
    contradiction = events[contradiction_at]
    assert contradiction["speaker_id"] == "speaker_1"
    assert "quince por ciento" in contradiction["quote"]
    assert "dos por ciento" in contradiction["related_quote"]

    strawman = next(alert for alert in alerts if alert["label"] == "strawman")
    assert strawman["lane"] == "rhetoric"
    dodge = next(alert for alert in alerts if alert["kind"] == "dodged_question")
    assert dodge["label"] == "non_reply"
    assert "informe de precios" in dodge["explanation"]


def test_live_audio_without_a_key_does_not_crash() -> None:
    app = create_app(Settings(duckdb_path=":memory:"))
    pcm = base64.b64encode(b"\x00\x00" * 16).decode("ascii")
    with TestClient(app) as client:
        with client.websocket_connect("/ws/session") as socket:
            socket.receive_json()
            socket.send_json({"type": "audio.chunk", "seq": 1, "timestamp_ms": 0, "pcm_base64": pcm})
            early = socket.receive_json()
            assert early["code"] == "not_listening"
            socket.send_json(
                {
                    "type": "session.start",
                    "mode": "live",
                    "sample_rate_hz": 16000,
                    "channels": 1,
                    "encoding": "pcm_s16le",
                }
            )
            status = socket.receive_json()
            assert status["state"] == "listening"
            socket.send_json({"type": "audio.chunk", "seq": 2, "timestamp_ms": 20, "pcm_base64": pcm})
            notice = socket.receive_json()
            assert notice["code"] == "provider_not_configured"
            socket.send_json({"type": "audio.chunk", "seq": 3, "timestamp_ms": 40, "pcm_base64": "@@@@"})
            invalid = socket.receive_json()
            assert invalid["code"] == "invalid_audio"


def test_unknown_fixture() -> None:
    app = create_app(Settings(duckdb_path=":memory:"))
    with TestClient(app) as client:
        with client.websocket_connect("/ws/session") as socket:
            socket.receive_json()
            socket.send_json({"type": "replay.start", "fixture": "missing"})
            error = socket.receive_json()
            assert error["code"] == "unknown_fixture"
            status = socket.receive_json()
            assert status["state"] == "error"


def _collect(pipeline: Pipeline, fixture: Fixture, services: LaneServices) -> list[ServerMessage]:
    import asyncio

    async def _run() -> list[ServerMessage]:
        return [item async for item in pipeline.iter_fixture("sess", fixture, services)]

    return asyncio.run(_run())


def test_non_verbatim_fallacy_is_dropped_and_cache_skips_the_second_check() -> None:
    spoken = "The unemployment rate is two percent, the lowest in history."
    shared = FactGold(
        standalone_claim="The unemployment rate is two percent and the lowest in history.",
        fast_verdict="supported",
        fast_confidence=0.7,
        fast_explanation="fast",
        escalated_verdict="refuted",
        escalated_confidence=0.9,
        escalated_explanation="reviewed",
        sources=[SourceLink(title="BLS", url="https://www.bls.gov/cps/")],
    )
    gold = {
        "u-a": UtteranceGold(contains_verifiable_claim=True, numerical_or_temporal=True, factcheck=shared),
        "u-b": UtteranceGold(
            contains_verifiable_claim=True,
            factcheck=FactGold(
                standalone_claim=shared.standalone_claim,
                fast_verdict="refuted",
                fast_confidence=0.4,
                fast_explanation="should not be called",
            ),
        ),
        "u-c": UtteranceGold(
            fallacies=[
                FallacyHit(
                    label="strawman",
                    confidence=0.95,
                    quote="this quote was never spoken anywhere in the turn",
                )
            ]
        ),
        "u-d": UtteranceGold(fallacies=[FallacyHit(label="ad_hominem", confidence=0.2, quote="")]),
    }
    fixture = Fixture(
        id="unit",
        title="unit",
        events=[
            FixtureUtterance(
                kind="utterance",
                utterance_id="u-a",
                speaker_id="speaker_1",
                speaker_label="Senator A",
                start_ms=0,
                end_ms=2000,
                text=spoken,
            ),
            FixtureUtterance(
                kind="utterance",
                utterance_id="u-b",
                speaker_id="speaker_1",
                speaker_label="Senator A",
                start_ms=3000,
                end_ms=5000,
                text="Again, the unemployment rate is two percent, the lowest in history.",
            ),
            FixtureUtterance(
                kind="utterance",
                utterance_id="u-c",
                speaker_id="speaker_1",
                speaker_label="Senator A",
                start_ms=6000,
                end_ms=8000,
                text="My opponent has a detailed tax plan on the table.",
            ),
            FixtureUtterance(
                kind="utterance",
                utterance_id="u-d",
                speaker_id="speaker_1",
                speaker_label="Senator A",
                start_ms=9000,
                end_ms=11000,
                text="The committee chair keeps interrupting the witness.",
            ),
        ],
    )
    checker = MockFactChecker(gold)
    escalator = MockEscalator(gold)
    services = LaneServices(
        triage=MockTriageProvider(gold),
        rewriter=MockRewriter(gold),
        factchecker=checker,
        escalator=escalator,
        embedder=HashingEmbedder(),
        judge=MockContradictionJudge(gold),
    )
    pipeline = Pipeline(Settings(), Ledger(":memory:"))
    messages = _collect(pipeline, fixture, services)
    alerts = [message for message in messages if isinstance(message, AlertCard)]
    assert checker.calls == 1
    assert escalator.calls == 1
    fact_alerts = [alert for alert in alerts if alert.lane == "fact_check"]
    assert len(fact_alerts) == 2
    assert all(alert.verdict == "refuted" for alert in fact_alerts)
    assert fact_alerts[1].escalated is True
    assert not any(alert.kind == "fallacy" for alert in alerts)
    pipeline.ledger.close()


def test_shipped_fixture_loads() -> None:
    fixture = load_fixture("sample_debate")
    assert fixture.id == "sample_debate"
    assert fixture.language == "es"
    assert fixture.fictional is True
    services = services_for_fixture(fixture)
    assert isinstance(services.factchecker, MockFactChecker)


def _escalate_all_case(settings: Settings, ledger: Ledger) -> tuple[list[AlertCard], MockEscalator]:
    """A refuted fast verdict at 0.95 on a non-numerical claim: `should_escalate` says no."""

    spoken = "Opening the economy always lowers the price of every imported good."
    gold = {
        "u-a": UtteranceGold(
            contains_verifiable_claim=True,
            factcheck=FactGold(
                standalone_claim="Opening the economy always lowers the price of every imported good.",
                fast_verdict="refuted",
                fast_confidence=0.95,
                fast_explanation="Preliminary verdict.",
                escalated_verdict="misleading",
                escalated_confidence=0.85,
                escalated_explanation="Reasoned explanation.",
                sources=[SourceLink(title="IMF", url="https://www.imf.org/x")],
            ),
        )
    }
    fixture = Fixture(
        id="unit",
        title="unit",
        events=[
            FixtureUtterance(
                kind="utterance", utterance_id="u-a", speaker_id="speaker_1", speaker_label="A",
                start_ms=0, end_ms=2000, text=spoken,
            )
        ],
    )
    escalator = MockEscalator(gold)
    services = LaneServices(
        triage=MockTriageProvider(gold),
        rewriter=MockRewriter(gold),
        factchecker=MockFactChecker(gold),
        escalator=escalator,
        embedder=HashingEmbedder(),
        judge=MockContradictionJudge(gold),
    )
    pipeline = Pipeline(settings, ledger)
    alerts = [m for m in _collect(pipeline, fixture, services) if isinstance(m, AlertCard) and m.lane == "fact_check"]
    return alerts, escalator


def test_live_default_does_not_escalate_a_confident_refuted_verdict() -> None:
    ledger = Ledger(":memory:")
    (alert,), escalator = _escalate_all_case(Settings(), ledger)
    assert escalator.calls == 0
    assert alert.escalated is False and alert.explanation == "Preliminary verdict."
    ledger.close()


def test_escalate_all_reviews_every_verdict_and_ignores_unreviewed_cache_rows() -> None:
    ledger = Ledger(":memory:")
    # The live path caches the fast, unescalated verdict first.
    _escalate_all_case(Settings(), ledger)
    (alert,), escalator = _escalate_all_case(Settings(factcheck_escalate_all=True), ledger)
    assert escalator.calls == 1
    assert alert.escalated is True
    assert (alert.verdict, alert.explanation) == ("misleading", "Reasoned explanation.")
    # The escalated row now serves both modes from the cache.
    (again,), escalator = _escalate_all_case(Settings(factcheck_escalate_all=True), ledger)
    assert escalator.calls == 0 and again.explanation == "Reasoned explanation."
    ledger.close()
