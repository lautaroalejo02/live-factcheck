"""ElevenLabs Scribe batch speech-to-text: request builder, parser, client.

Used by the offline clip tool (`clip/`), not by the live socket. One audio file
goes up, one diarized transcript with word timestamps comes back.

Confirmed against the ElevenLabs API reference "Create transcript"
(https://elevenlabs.io/docs/api-reference/speech-to-text/convert, read 2026-12-21):

  POST https://api.elevenlabs.io/v1/speech-to-text
  Regional hosts: api.us.elevenlabs.io, api.eu.residency.elevenlabs.io,
  api.in.residency.elevenlabs.io, api.sg.residency.elevenlabs.io.
  Auth: header `xi-api-key` (shown in the reference's code samples).
  Body: multipart/form-data. Fields used here:
    model_id (required string; the reference lists no enum, its examples use
      `scribe_v2`, and other field descriptions mention `scribe_v3`),
    file (the audio or video file, at least 100 ms, under 5.0 GB),
    language_code (ISO-639-1 or ISO-639-3; omitted means auto-detect),
    diarize (boolean), num_speakers (integer, at most 32; omitted means the model
    maximum), timestamps_granularity (`word` or `character`),
    tag_audio_events (boolean).
  Query: `enable_logging` (default true; false is zero retention, enterprise only).
    Not sent.
  200 body (`SpeechToTextChunkResponseModel`): language_code, language_probability,
    text, words[], transcription_id, audio_duration_secs, ... Each word has
    `text`, `type` (`word`, `spacing`, `audio_event`), `start` and `end` in
    seconds (nullable), `speaker_id` (nullable), `logprob`.
  The 200 union also allows a multichannel body (`transcripts[]`, one chunk model
    per channel) and a webhook acknowledgement (`message`, `request_id`). This
    client never asks for either; the parser merges channels if they appear and
    rejects an acknowledgement.
  422: `detail` is a list of {loc, msg, type}.

Not stated by the reference, so not relied on: defaults for `diarize`,
`timestamps_granularity` and `tag_audio_events` (all three are sent explicitly),
a maximum audio duration, and rate limits. Nothing here has been run against the
live API; tests use `httpx.MockTransport`.
"""

from __future__ import annotations

import mimetypes
from pathlib import Path
from typing import Any

import httpx
from pydantic import BaseModel, Field

from live_factcheck.config import key_configured
from live_factcheck.providers.base import ProviderNotConfigured, ProviderUnavailable
from live_factcheck.providers.http import _redact, _vendor_error_text, shared_client

PROVIDER_NAME = "elevenlabs-scribe-batch"
DEFAULT_BASE_URL = "https://api.elevenlabs.io"
BATCH_PATH = "/v1/speech-to-text"
DEFAULT_BATCH_MODEL = "scribe_v2"
# A one-minute clip transcribes in seconds; the cap is for long files on slow links.
BATCH_TIMEOUT_S = 600.0


class BatchWord(BaseModel):
    """One timed token. `kind` is the vendor's `type`: word, spacing, or audio_event."""

    text: str
    kind: str = "word"
    start_ms: int | None = None
    end_ms: int | None = None
    speaker_id: str | None = None


class BatchTranscript(BaseModel):
    language_code: str | None = None
    language_probability: float | None = None
    text: str = ""
    duration_ms: int | None = None
    transcription_id: str | None = None
    words: list[BatchWord] = Field(default_factory=list)


def batch_url(base_url: str = DEFAULT_BASE_URL) -> str:
    return base_url.rstrip("/") + BATCH_PATH


def build_batch_form(
    model: str,
    *,
    language: str = "",
    diarize: bool = True,
    num_speakers: int | None = None,
) -> dict[str, str]:
    """Multipart text fields. Booleans go as lowercase strings, as form fields do."""

    if not model.strip():
        raise ValueError("model_id is required")
    form = {
        "model_id": model.strip(),
        "diarize": "true" if diarize else "false",
        "timestamps_granularity": "word",
        "tag_audio_events": "false",
    }
    if language.strip():
        form["language_code"] = language.strip()
    if num_speakers is not None:
        if not 1 <= num_speakers <= 32:
            raise ValueError("num_speakers must be between 1 and 32")
        form["num_speakers"] = str(num_speakers)
    return form


def _ms(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return max(0, round(float(value) * 1000))


def _words(raw: object) -> list[BatchWord]:
    words: list[BatchWord] = []
    if not isinstance(raw, list):
        return words
    for item in raw:
        if not isinstance(item, dict):
            continue
        text = item.get("text")
        if not isinstance(text, str):
            continue
        kind = item.get("type") if isinstance(item.get("type"), str) else "word"
        speaker = item.get("speaker_id")
        words.append(
            BatchWord(
                text=text,
                kind=str(kind),
                start_ms=_ms(item.get("start")),
                end_ms=_ms(item.get("end")),
                speaker_id=speaker if isinstance(speaker, str) and speaker else None,
            )
        )
    return words


def parse_batch_transcript(payload: dict[str, Any]) -> BatchTranscript:
    """Turn a 200 body into a `BatchTranscript`. Raises ProviderUnavailable on an acknowledgement."""

    if "transcripts" in payload and isinstance(payload["transcripts"], list):
        channels = [item for item in payload["transcripts"] if isinstance(item, dict)]
        words = [word for channel in channels for word in _words(channel.get("words"))]
        words.sort(key=lambda word: (word.start_ms is None, word.start_ms or 0))
        first = channels[0] if channels else {}
        return BatchTranscript(
            language_code=first.get("language_code") if isinstance(first.get("language_code"), str) else None,
            text=" ".join(str(channel.get("text", "")).strip() for channel in channels).strip(),
            duration_ms=_ms(payload.get("audio_duration_secs")),
            transcription_id=payload.get("transcription_id") if isinstance(payload.get("transcription_id"), str) else None,
            words=words,
        )
    if "words" not in payload:
        if "request_id" in payload:
            raise ProviderUnavailable(PROVIDER_NAME, "got a webhook acknowledgement, not a transcript")
        raise ProviderUnavailable(PROVIDER_NAME, "response has no words")
    probability = payload.get("language_probability")
    return BatchTranscript(
        language_code=payload.get("language_code") if isinstance(payload.get("language_code"), str) else None,
        language_probability=float(probability) if isinstance(probability, (int, float)) else None,
        text=payload.get("text") if isinstance(payload.get("text"), str) else "",
        duration_ms=_ms(payload.get("audio_duration_secs")),
        transcription_id=payload.get("transcription_id") if isinstance(payload.get("transcription_id"), str) else None,
        words=_words(payload.get("words")),
    )


def _error_text(response: httpx.Response) -> str:
    """Vendor error text, including a 422 `detail` list of {loc, msg, type}."""

    text = _vendor_error_text(response)
    if text:
        return text
    try:
        payload = response.json()
    except ValueError:
        return ""
    detail = payload.get("detail") if isinstance(payload, dict) else None
    if isinstance(detail, list):
        return "; ".join(str(item.get("msg")) for item in detail if isinstance(item, dict) and item.get("msg"))
    if isinstance(detail, dict):
        return str(detail.get("message") or detail.get("status") or "")
    return ""


class ElevenLabsBatchTranscriber:
    def __init__(
        self,
        api_key: str,
        model: str = DEFAULT_BATCH_MODEL,
        language: str = "es",
        *,
        base_url: str = DEFAULT_BASE_URL,
        num_speakers: int | None = None,
        client: httpx.AsyncClient | None = None,
        timeout_s: float = BATCH_TIMEOUT_S,
    ) -> None:
        self.api_key = api_key
        self.model = model or DEFAULT_BATCH_MODEL
        self.language = language
        self.base_url = base_url
        self.num_speakers = num_speakers
        self.client = client
        self.timeout_s = timeout_s

    async def transcribe(self, path: str | Path) -> BatchTranscript:
        if not key_configured(self.api_key):
            raise ProviderNotConfigured(PROVIDER_NAME, "ELEVENLABS_API_KEY")
        audio = Path(path)
        form = build_batch_form(self.model, language=self.language, num_speakers=self.num_speakers)
        content_type = mimetypes.guess_type(audio.name)[0] or "application/octet-stream"
        http = self.client or shared_client()
        try:
            with audio.open("rb") as handle:
                response = await http.post(
                    batch_url(self.base_url),
                    data=form,
                    files={"file": (audio.name, handle, content_type)},
                    headers={"xi-api-key": self.api_key.strip()},
                    timeout=httpx.Timeout(self.timeout_s),
                )
        except httpx.TimeoutException:
            raise ProviderUnavailable(PROVIDER_NAME, f"timed out after {self.timeout_s:g}s") from None
        except httpx.HTTPError as exc:
            raise ProviderUnavailable(PROVIDER_NAME, f"transport error ({type(exc).__name__})") from None
        if not 200 <= response.status_code < 300:
            detail = f"HTTP {response.status_code}"
            vendor = _redact(_error_text(response), self.api_key)[:200]
            raise ProviderUnavailable(PROVIDER_NAME, f"{detail} {vendor}".strip())
        try:
            payload = response.json()
        except ValueError:
            raise ProviderUnavailable(PROVIDER_NAME, "response body is not JSON") from None
        if not isinstance(payload, dict):
            raise ProviderUnavailable(PROVIDER_NAME, "response body is not a JSON object")
        return parse_batch_transcript(payload)
