"""Batch Scribe: request builder, parser, and client over a mock transport. No vendor calls."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from live_factcheck.config import Settings
from live_factcheck.providers.base import ProviderNotConfigured, ProviderUnavailable
from live_factcheck.providers.elevenlabs_batch import (
    DEFAULT_BATCH_MODEL,
    ElevenLabsBatchTranscriber,
    batch_url,
    build_batch_form,
    parse_batch_transcript,
)

FAKE_KEY = "test-key-not-real"

DOC_EXAMPLE = {
    "language_code": "es",
    "language_probability": 0.98,
    "text": "La inflación bajó.",
    "words": [
        {"text": "La", "start": 0.0, "end": 0.12, "type": "word", "speaker_id": "speaker_0", "logprob": -0.1},
        {"text": " ", "start": 0.12, "end": 0.15, "type": "spacing", "speaker_id": "speaker_0", "logprob": 0},
        {"text": "inflación", "start": 0.15, "end": 0.7, "type": "word", "speaker_id": "speaker_0", "logprob": -0.2},
        {"text": " ", "start": 0.7, "end": 0.72, "type": "spacing", "speaker_id": "speaker_0", "logprob": 0},
        {"text": "bajó.", "start": 0.72, "end": 1.1049, "type": "word", "speaker_id": "speaker_0", "logprob": -0.3},
    ],
    "transcription_id": "tr_1",
    "audio_duration_secs": 1.2,
}


def test_settings_default_batch_model() -> None:
    assert Settings().elevenlabs_batch_model == DEFAULT_BATCH_MODEL == "scribe_v2"


def test_batch_url_and_regional_host() -> None:
    assert batch_url() == "https://api.elevenlabs.io/v1/speech-to-text"
    assert batch_url("https://api.eu.residency.elevenlabs.io/") == "https://api.eu.residency.elevenlabs.io/v1/speech-to-text"


def test_form_sends_documented_fields_explicitly() -> None:
    form = build_batch_form("scribe_v2", language="es")
    assert form == {
        "model_id": "scribe_v2",
        "diarize": "true",
        "timestamps_granularity": "word",
        "tag_audio_events": "false",
        "language_code": "es",
    }


def test_form_omits_empty_language_and_validates_speakers() -> None:
    form = build_batch_form("scribe_v2", language="", num_speakers=2)
    assert "language_code" not in form
    assert form["num_speakers"] == "2"
    with pytest.raises(ValueError):
        build_batch_form("scribe_v2", num_speakers=33)
    with pytest.raises(ValueError):
        build_batch_form("  ")


def test_parser_converts_seconds_to_ms_and_keeps_types() -> None:
    transcript = parse_batch_transcript(DOC_EXAMPLE)
    assert transcript.language_code == "es"
    assert transcript.duration_ms == 1200
    assert transcript.transcription_id == "tr_1"
    assert [word.kind for word in transcript.words] == ["word", "spacing", "word", "spacing", "word"]
    last = transcript.words[-1]
    assert (last.text, last.start_ms, last.end_ms, last.speaker_id) == ("bajó.", 720, 1105, "speaker_0")


def test_parser_tolerates_null_timestamps_and_speakers() -> None:
    payload = {"language_code": "es", "language_probability": 0.5, "text": "hola", "words": [
        {"text": "hola", "type": "word", "start": None, "end": None, "speaker_id": None, "logprob": 0},
        "garbage",
    ]}
    transcript = parse_batch_transcript(payload)
    assert len(transcript.words) == 1
    assert transcript.words[0].start_ms is None and transcript.words[0].speaker_id is None


def test_parser_merges_multichannel_by_time() -> None:
    payload = {
        "transcripts": [
            {"language_code": "es", "text": "b", "words": [{"text": "b", "type": "word", "start": 1.0, "end": 1.2}]},
            {"language_code": "es", "text": "a", "words": [{"text": "a", "type": "word", "start": 0.1, "end": 0.3}]},
        ],
        "audio_duration_secs": 2,
    }
    transcript = parse_batch_transcript(payload)
    assert [word.text for word in transcript.words] == ["a", "b"]
    assert transcript.duration_ms == 2000


def test_parser_rejects_webhook_acknowledgement() -> None:
    with pytest.raises(ProviderUnavailable):
        parse_batch_transcript({"message": "ok", "request_id": "r1", "transcription_id": None})


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_transcribe_posts_multipart_with_key_header(tmp_path: Path) -> None:
    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"RIFF0000WAVEfake")
    seen: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["method"] = request.method
        seen["key"] = request.headers.get("xi-api-key")
        seen["type"] = request.headers.get("content-type", "")
        seen["body"] = request.read()
        return httpx.Response(200, json=DOC_EXAMPLE)

    async def run():
        async with _client(handler) as client:
            return await ElevenLabsBatchTranscriber(FAKE_KEY, "scribe_v2", "es", client=client).transcribe(audio)

    transcript = asyncio.run(run())
    assert transcript.text == "La inflación bajó."
    assert seen["method"] == "POST"
    assert seen["url"] == "https://api.elevenlabs.io/v1/speech-to-text"
    assert seen["key"] == FAKE_KEY
    assert str(seen["type"]).startswith("multipart/form-data")
    body = bytes(seen["body"])  # type: ignore[arg-type]
    for field, value in (("model_id", b"scribe_v2"), ("diarize", b"true"), ("timestamps_granularity", b"word"), ("language_code", b"es")):
        assert f'name="{field}"'.encode() in body
        assert value in body
    assert b'name="file"; filename="clip.wav"' in body
    assert b"RIFF0000WAVEfake" in body


def test_transcribe_maps_422_to_unavailable_without_leaking_key(tmp_path: Path) -> None:
    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"x")

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"detail": [{"loc": ["body", "model_id"], "msg": f"bad model {FAKE_KEY}", "type": "value_error"}]})

    async def run():
        async with _client(handler) as client:
            await ElevenLabsBatchTranscriber(FAKE_KEY, client=client).transcribe(audio)

    with pytest.raises(ProviderUnavailable) as caught:
        asyncio.run(run())
    message = str(caught.value)
    assert "HTTP 422" in message and "bad model" in message
    assert FAKE_KEY not in message


def test_transcribe_requires_key(tmp_path: Path) -> None:
    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"x")
    with pytest.raises(ProviderNotConfigured):
        asyncio.run(ElevenLabsBatchTranscriber("").transcribe(audio))


def test_transcribe_rejects_non_json(tmp_path: Path) -> None:
    audio = tmp_path / "clip.wav"
    audio.write_bytes(b"x")

    async def run():
        async with _client(lambda request: httpx.Response(200, content=b"<html>")) as client:
            await ElevenLabsBatchTranscriber(FAKE_KEY, client=client).transcribe(audio)

    with pytest.raises(ProviderUnavailable):
        asyncio.run(run())


def test_doc_example_round_trips_as_json() -> None:
    # The parser takes the decoded body; make sure it is plain JSON data.
    assert parse_batch_transcript(json.loads(json.dumps(DOC_EXAMPLE))).words
