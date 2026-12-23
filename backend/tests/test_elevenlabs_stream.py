"""Live Scribe path against a local fake Scribe server. No vendor is contacted."""

from __future__ import annotations

import asyncio
from http import HTTPStatus

import pytest

from live_factcheck.config import Settings
from live_factcheck.guards import quote_verbatim
from live_factcheck.providers.base import AsrUtterance, ProviderNotConfigured
from live_factcheck.providers.elevenlabs import ElevenLabsScribeProvider
from live_harness import (
    API_KEY,
    CLAIM_TEXT,
    OTHER_TEXT,
    PCM,
    Backend,
    FakeScribe,
    StubFactChecker,
    StubLanes,
    committed,
    diarized,
    no_live_tasks,
    partial,
    run,
    wait_for,
)


# -- provider unit tests ---------------------------------------------------------


def test_url_rules() -> None:
    default = ElevenLabsScribeProvider("k").websocket_url()
    assert default.startswith("wss://api.elevenlabs.io/v1/speech-to-text/realtime?")
    for part in ("model_id=scribe_v3_live", "audio_format=pcm_16000", "diarize=true", "infer_speaker_names=true", "language_code=es"):
        assert part in default
    assert "commit_strategy=vad" in default

    other = ElevenLabsScribeProvider("k", language_code="en").websocket_url()
    assert "language_code=en" in other and "diarize=true" in other

    empty = ElevenLabsScribeProvider("k", language_code="  ").websocket_url()
    assert "language_code" not in empty and "diarize=true" in empty

    local = ElevenLabsScribeProvider("k", base_url="ws://127.0.0.1:9/").websocket_url()
    assert local.startswith("ws://127.0.0.1:9/v1/speech-to-text/realtime?")


def test_connect_without_a_key_raises_not_configured() -> None:
    with pytest.raises(ProviderNotConfigured):
        asyncio.run(ElevenLabsScribeProvider("").connect())


def test_stream_sends_audio_and_yields_parsed_events() -> None:
    async def scenario() -> None:
        async with FakeScribe() as scribe:
            provider = scribe.provider()

            async def audio():
                yield PCM
                await wait_for(scribe.connected)
                await scribe.send(partial("La inflación"))
                await scribe.send(committed(0, CLAIM_TEXT))
                await scribe.send(diarized(0, CLAIM_TEXT))
                await asyncio.sleep(0.05)

            seen = []
            async for event in provider.stream(audio(), drain_s=0.05):
                seen.append(event)
            assert [type(event) for event in seen] == [AsrUtterance, AsrUtterance]
            assert seen[0].is_final is False and seen[1].utterance_id == "segment-0"
            assert scribe.audio_frames()[0]["audio_base_64"] == PCM
            # Audio ended, so the stream committed once and closed the socket.
            assert scribe.received[-1] == {
                "message_type": "input_audio_chunk",
                "audio_base_64": "",
                "commit": True,
                "sample_rate": 16000,
            }
            await asyncio.wait_for(scribe.closed.wait(), 5)
        await no_live_tasks()

    run(scenario)


# -- live session over the real backend -----------------------------------------------


def test_audio_is_forwarded_with_auth_header_and_documented_shape() -> None:
    async def scenario() -> None:
        async with FakeScribe() as scribe, Backend(scribe.provider) as backend:
            client = await backend.client()
            status = await client.start_live()
            assert status["state"] == "listening"
            await wait_for(scribe.connected)
            await client.audio(7)
            ack = await client.recv_until(lambda frame: frame["type"] == "audio.ack")
            assert ack["seq"] == 7 and ack["accepted_bytes"] == 320
            await wait_for(scribe.audio_seen)
            assert scribe.headers["xi-api-key"] == API_KEY
            assert "model_id=scribe_v3_live" in scribe.path
            assert "language_code=es" in scribe.path
            assert "diarize=true" in scribe.path
            assert scribe.audio_frames() == [
                {"message_type": "input_audio_chunk", "audio_base_64": PCM, "commit": False, "sample_rate": 16000}
            ]
            await client.stop()
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_scribe_events_become_client_messages() -> None:
    async def scenario() -> None:
        async with FakeScribe() as scribe, Backend(scribe.provider) as backend:
            client = await backend.client()
            await client.start_live()
            await wait_for(scribe.connected)

            await scribe.send(partial("Gracias por la"))
            delta = await client.recv_until(lambda frame: frame["type"] == "transcript.delta")
            assert delta["utterance_id"] == "partial-current"
            assert delta["is_final"] is False
            assert delta["text"] == "Gracias por la"

            # committed_transcript must not produce anything; the next frame is the diarized turn.
            await scribe.send(committed(0, OTHER_TEXT))
            await scribe.send(diarized(0, OTHER_TEXT, speaker="speaker_0"))
            final = await client.recv()
            assert final["type"] == "transcript.delta"
            assert final["utterance_id"] == "segment-0"
            assert final["is_final"] is True
            assert final["speaker_id"] == "speaker_0"
            assert final["speaker_label"] == "Hablante 1"
            assert final["start_ms"] == 1000

            await scribe.send({"message_type": "speaker_names", "speaker_names": {"speaker_0": "Ministro"}})
            renamed = await client.recv()
            assert renamed["type"] == "speakers.renamed"
            assert renamed["names"] == {"speaker_0": "Ministro"}

            await scribe.send(diarized(1, "Otra frase de la misma persona, sin datos.", speaker="speaker_0", start=9.0))
            second = await client.recv()
            assert second["utterance_id"] == "segment-1"
            assert second["speaker_label"] == "Ministro"

            await scribe.send(diarized(2, "Una tercera frase de otra persona distinta.", speaker="speaker_1", start=20.0))
            third = await client.recv()
            assert third["speaker_id"] == "speaker_1"
            await scribe.send({"message_type": "speakers_merged", "from_speaker_id": "speaker_1", "to_speaker_id": "speaker_0"})
            merged = await client.recv_until(lambda frame: frame["type"] == "speakers.merged")
            assert merged["merges"][0]["from_speaker_id"] == "speaker_1"
            assert merged["merges"][0]["to_speaker_id"] == "speaker_0"
            assert "segment-2" in merged["affected_utterance_ids"]

            await client.stop()
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_final_turn_reaches_the_pipeline_and_produces_a_card() -> None:
    async def scenario() -> None:
        lanes = StubLanes()
        async with FakeScribe() as scribe, Backend(scribe.provider, lanes) as backend:
            client = await backend.client()
            await client.start_live()
            await wait_for(scribe.connected)
            await scribe.send(diarized(0, CLAIM_TEXT))
            delta = await client.recv()
            assert delta["type"] == "transcript.delta" and delta["is_final"] is True
            card = await client.recv()
            assert card["type"] == "alert.card"
            assert card["lane"] == "fact_check"
            assert card["verdict"] == "refuted"
            assert card["utterance_id"] == "segment-0"
            assert quote_verbatim(card["quote"], CLAIM_TEXT)
            assert card["sources"][0]["url"] == "https://www.indec.gob.ar/"
            assert isinstance(card["latency_ms"], int)
            # The turn's delta was sent once, not a second time by the pipeline.
            await scribe.send(partial("Nada más por ahora"))
            after = await client.recv()
            assert after["utterance_id"] == "partial-current"
            await client.stop()
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_transcript_and_audio_flow_while_a_fact_check_is_still_running() -> None:
    async def scenario() -> None:
        gate = asyncio.Event()
        checker = StubFactChecker(gate)
        lanes = StubLanes(factchecker=checker)
        async with FakeScribe() as scribe, Backend(scribe.provider, lanes) as backend:
            client = await backend.client()
            await client.start_live()
            await wait_for(scribe.connected)

            await scribe.send(diarized(0, CLAIM_TEXT))
            first = await client.recv()
            assert first["utterance_id"] == "segment-0"
            await wait_for(checker.started)  # the lane is now blocked on the gate

            # Everything below happens while the fact-check has not returned.
            await scribe.send(partial("Mientras tanto"))
            assert (await client.recv())["utterance_id"] == "partial-current"
            await scribe.send(diarized(1, OTHER_TEXT, start=10.0))
            second = await client.recv()
            assert second["type"] == "transcript.delta" and second["utterance_id"] == "segment-1"
            await client.audio(1)
            ack = await client.recv()
            assert ack["type"] == "audio.ack"
            await wait_for(scribe.audio_seen)

            gate.set()
            card = await client.recv_until(lambda frame: frame["type"] == "alert.card")
            assert card["utterance_id"] == "segment-0"
            await client.stop()
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_final_turns_run_through_the_pipeline_in_order_one_at_a_time() -> None:
    """With FACTCHECK_CONCURRENCY=1 the slow phase is strictly one turn at a time, in order."""

    async def scenario() -> None:
        gate = asyncio.Event()
        checker = StubFactChecker(gate)
        settings = Settings(
            duckdb_path=":memory:",
            asr_provider="elevenlabs",
            elevenlabs_api_key=API_KEY,
            factcheck_concurrency=1,
        )
        async with FakeScribe() as scribe, Backend(
            scribe.provider, StubLanes(factchecker=checker), settings=settings
        ) as backend:
            client = await backend.client()
            await client.start_live()
            await wait_for(scribe.connected)
            await scribe.send(diarized(0, CLAIM_TEXT))
            await scribe.send(diarized(1, CLAIM_TEXT.replace("dos", "tres"), start=10.0))
            await client.recv_until(lambda frame: frame.get("utterance_id") == "segment-1")
            await wait_for(checker.started)
            assert checker.calls == 1  # the second turn waits for the first
            gate.set()
            cards = [await client.recv_until(lambda frame: frame["type"] == "alert.card") for _ in range(2)]
            assert [card["utterance_id"] for card in cards] == ["segment-0", "segment-1"]
            await client.stop()
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_session_stop_closes_the_upstream_socket() -> None:
    async def scenario() -> None:
        async with FakeScribe() as scribe, Backend(scribe.provider) as backend:
            client = await backend.client()
            await client.start_live()
            await wait_for(scribe.connected)
            await client.stop()
            await wait_for(scribe.closed)
            await no_live_tasks(connected=True)
            # Chunks still in flight after stop are ignored quietly.
            await client.audio(9)
            await client.send({"type": "nope"})
            assert (await client.recv())["code"] == "invalid_message"
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_client_disconnect_closes_the_upstream_socket() -> None:
    async def scenario() -> None:
        async with FakeScribe() as scribe, Backend(scribe.provider) as backend:
            client = await backend.client()
            await client.start_live()
            await wait_for(scribe.connected)
            await client.close()
            await wait_for(scribe.closed)
            await no_live_tasks()

    run(scenario)


def test_restarting_a_live_session_reuses_the_socket_without_id_collisions() -> None:
    async def scenario() -> None:
        async with FakeScribe() as scribe, Backend(scribe.provider) as backend:
            client = await backend.client()
            await client.start_live()
            await wait_for(scribe.connected)
            await scribe.send(diarized(0, OTHER_TEXT))
            assert (await client.recv())["utterance_id"] == "segment-0"
            await client.stop()
            await wait_for(scribe.closed)
            scribe.connected.clear()
            await client.start_live()
            await wait_for(scribe.connected)
            await scribe.send(diarized(0, OTHER_TEXT, start=50.0))
            assert (await client.recv())["utterance_id"] == "c2-segment-0"
            await client.stop()
            await client.close()
        await no_live_tasks()

    run(scenario)


# -- failures ------------------------------------------------------------------------


async def _expect_unavailable(client, *, key_free_of: str = API_KEY) -> dict:
    error = await client.recv_until(lambda frame: frame["type"] == "error")
    assert error["code"] == "provider_unavailable"
    assert key_free_of not in error["message"]
    status = await client.recv()
    assert status["type"] == "session.status" and status["state"] == "error"
    assert key_free_of not in status["detail"]
    return error


async def _socket_still_open(client) -> None:
    await client.audio(99)  # quietly ignored
    await client.send({"type": "nope"})
    assert (await client.recv())["code"] == "invalid_message"
    await client.stop()


def test_upstream_refusing_the_handshake_is_provider_unavailable() -> None:
    async def scenario() -> None:
        async with FakeScribe(refuse_with=HTTPStatus.UNAUTHORIZED) as scribe, Backend(scribe.provider) as backend:
            client = await backend.client()
            await client.send({"type": "session.start", "mode": "live"})
            error = await _expect_unavailable(client)
            assert "401" in error["message"]
            await _socket_still_open(client)
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_upstream_unreachable_is_provider_unavailable() -> None:
    async def scenario() -> None:
        async with FakeScribe() as scribe:
            dead_port_provider = ElevenLabsScribeProvider(API_KEY, base_url="ws://127.0.0.1:1")
            del scribe
            async with Backend(lambda: dead_port_provider) as backend:
                client = await backend.client()
                await client.send({"type": "session.start", "mode": "live"})
                await _expect_unavailable(client)
                await _socket_still_open(client)
                await client.close()
        await no_live_tasks()

    run(scenario)


def test_upstream_dropping_mid_stream_is_provider_unavailable() -> None:
    async def scenario() -> None:
        async with FakeScribe() as scribe, Backend(scribe.provider) as backend:
            client = await backend.client()
            await client.start_live()
            await wait_for(scribe.connected)
            await scribe.drop(1011)
            await _expect_unavailable(client)
            await _socket_still_open(client)
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_scribe_error_event_is_provider_unavailable_and_never_echoes_the_key() -> None:
    async def scenario() -> None:
        async with FakeScribe() as scribe, Backend(scribe.provider) as backend:
            client = await backend.client()
            await client.start_live()
            await wait_for(scribe.connected)
            await scribe.send({"message_type": "auth_error", "error": f"invalid key {API_KEY}"})
            error = await _expect_unavailable(client)
            assert "auth_error" in error["message"]
            await _socket_still_open(client)
            await client.close()
        await no_live_tasks()

    run(scenario)


def test_a_failing_lane_does_not_stop_audio_or_transcripts() -> None:
    from live_factcheck.providers.base import ProviderUnavailable

    class Broken(StubFactChecker):
        async def check(self, request):  # type: ignore[override]
            raise ProviderUnavailable("perplexity", "boom")

    async def scenario() -> None:
        async with FakeScribe() as scribe, Backend(scribe.provider, StubLanes(factchecker=Broken())) as backend:
            client = await backend.client()
            await client.start_live()
            await wait_for(scribe.connected)
            await scribe.send(diarized(0, CLAIM_TEXT))
            assert (await client.recv())["type"] == "transcript.delta"
            error = await client.recv()
            assert error["type"] == "error" and error["code"] == "provider_unavailable"
            await scribe.send(diarized(1, OTHER_TEXT, start=10.0))
            assert (await client.recv())["utterance_id"] == "segment-1"
            await client.audio(1)
            assert (await client.recv())["type"] == "audio.ack"
            await client.stop()
            await client.close()
        await no_live_tasks()

    run(scenario)
