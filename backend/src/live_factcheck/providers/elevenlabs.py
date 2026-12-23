"""ElevenLabs Scribe v3 Live: event parser and WebSocket client.

Confirmed against the ElevenLabs docs (read 2026-12-18):

Socket (AsyncAPI reference,
https://elevenlabs.io/docs/api-reference/speech-to-text/v-1-speech-to-text-realtime):
  GET wss://api.elevenlabs.io/v1/speech-to-text/realtime
  `model_id` is `scribe_v2_realtime` (default) or `scribe_v3_live`. `audio_format`
  accepts `pcm_16000` among others. Other query parameters used here:
  `language_code`, `diarize`, `infer_speaker_names`, `commit_strategy`
  (`manual` default, `vad`, `turn_prediction`). Regional hosts exist
  (`api.us.elevenlabs.io`, `api.eu.residency.elevenlabs.io`, ...); this module
  takes the host as `base_url`.
Auth: header `xi-api-key` (same reference). A single-use `token` query parameter
  exists for browsers; the backend uses the header.
Client audio frame (same reference; server-side guide
  https://elevenlabs.io/docs/eleven-api/guides/how-to/speech-to-text/realtime/server-side-streaming):
  {"message_type": "input_audio_chunk", "audio_base_64": "...", "commit": false,
   "sample_rate": 16000}
  `commit: true` commits the segment; an empty `audio_base_64` with `commit: true`
  is the documented way to commit without new audio. The server closes the socket
  after 15 s without any client message.
Server events (same reference and
  https://elevenlabs.io/docs/eleven-api/guides/how-to/speech-to-text/realtime/event-reference):
  `session_started`, `partial_transcript`, `committed_transcript` (with
  `segment_index` when diarizing), `committed_transcript_with_timestamps`,
  `diarized_transcript` (`segment_index`, `text`, `words[]` with `speaker_id`,
  `start`/`end` in seconds), `speakers_merged` (`from_speaker_id`,
  `to_speaker_id`), `speaker_names` (`speaker_names` map, sent in full each time
  it changes, diarization page
  https://elevenlabs.io/docs/eleven-api/guides/how-to/speech-to-text/realtime/diarization),
  and error events that all carry `error`: `error`, `auth_error`, `quota_exceeded`,
  `commit_throttled`, `unaccepted_terms`, `rate_limited`, `queue_overflow`,
  `resource_exhausted`, `session_time_limit_exceeded`, `input_error`,
  `invalid_request`, `chunk_size_exceeded`, `insufficient_audio_activity`,
  `transcriber_error`. The docs say an error event is sent before the socket
  closes. `warning` and `keyterms_update_rejected` are non-fatal.
Commits (transcripts page
  https://elevenlabs.io/docs/eleven-api/guides/how-to/speech-to-text/realtime/transcripts-and-commit-strategies):
  "Every commit is followed by a separate `diarized_transcript` event with the
  matching `segment_index`." With the default `manual` strategy the server only
  commits by itself after about 36 s of audio, which is far too slow for turn
  by turn fact-checking, so the URL asks for `commit_strategy=vad`.
Diarization limits: `scribe_v3_live` only; not with `filter_background_audio`;
  `infer_speaker_names` requires `diarize`, and cannot be combined with
  `entity_redaction`.

Unverified (the docs do not say, and nothing here calls the live API):
  - that `diarize=true` together with `commit_strategy=vad` behaves as the
    diarization page describes for manual commits (no page forbids it);
  - the allowed `language_code` values;
  - numeric WebSocket close codes (none are documented);
  - a dedicated end-of-stream message (none documented; the documented pattern
    is a final commit, then close);
  - whether `diarized_transcript` for the last commit arrives before the server
    closes, so a stop discards a turn that is still being diarized.

`language_code` defaults to `es` (Argentine / Rioplatense demo). Set
`ELEVENLABS_LANGUAGE` to another code, or leave it empty to omit the parameter.

With diarize=true, `committed_transcript` is not delayed, and a `diarized_transcript`
follows it with the same `segment_index`. The parser ignores committed text so a
segment is not emitted twice, and it emits partials as non-final updates.
`speakers_merged` uses from_speaker_id -> to_speaker_id. Apply merges in order;
speaker ids are never reused.
"""

import asyncio
import contextlib
import json
import logging
from collections.abc import AsyncIterator
from urllib.parse import quote

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import ConnectionClosed, InvalidStatus, WebSocketException

from live_factcheck.config import key_configured
from live_factcheck.providers.base import (
    AsrEvent,
    AsrSpeakerMerge,
    AsrSpeakerNames,
    AsrUtterance,
    ProviderNotConfigured,
    ProviderUnavailable,
)

logger = logging.getLogger(__name__)

PROVIDER_NAME = "elevenlabs-scribe"
DEFAULT_BASE_URL = "wss://api.elevenlabs.io"
REALTIME_PATH = "/v1/speech-to-text/realtime"

# Every message_type the event reference lists as an error. Each is followed by a
# close, so each one ends the session.
ERROR_MESSAGE_TYPES = frozenset(
    {
        "error",
        "auth_error",
        "quota_exceeded",
        "commit_throttled",
        "unaccepted_terms",
        "rate_limited",
        "queue_overflow",
        "resource_exhausted",
        "session_time_limit_exceeded",
        "input_error",
        "invalid_request",
        "chunk_size_exceeded",
        "insufficient_audio_activity",
        "transcriber_error",
    }
)


def parse_elevenlabs_event(event: dict[str, object]) -> AsrEvent | None:
    message_type = event.get("message_type")
    if message_type == "partial_transcript":
        return _utterance_from_words(event, utterance_id="partial-current", is_final=False)
    if message_type == "diarized_transcript":
        segment = event.get("segment_index")
        utterance_id = f"segment-{segment}" if isinstance(segment, int) else "segment-unknown"
        return _utterance_from_words(event, utterance_id=utterance_id, is_final=True)
    if message_type == "speakers_merged":
        source = event.get("from_speaker_id")
        target = event.get("to_speaker_id")
        if not isinstance(source, str) or not isinstance(target, str):
            return None
        return AsrSpeakerMerge(from_speaker_id=source, to_speaker_id=target)
    if message_type == "speaker_names":
        names = event.get("speaker_names")
        if not isinstance(names, dict):
            return None
        clean = {str(key): str(value) for key, value in names.items() if isinstance(value, str)}
        return AsrSpeakerNames(names=clean)
    return None


def parse_elevenlabs_events(event: dict[str, object]) -> list[AsrEvent]:
    """Like `parse_elevenlabs_event`, but one utterance per speaker inside a transcript.

    A Scribe segment ends on silence, not on a change of speaker, so in a fast
    exchange one segment carries two or more voices. The word list says who spoke
    each word. This splits the segment where the speaker changes, so the second
    voice is not shown, triaged, or stored under the first speaker's id.

    Ids: a segment with one speaker keeps `segment-N` (or `partial-current`).
    With several, the runs are `segment-N-0`, `segment-N-1`, ... and partial runs
    are `partial-current`, `partial-current-1`, ...
    """

    message_type = event.get("message_type")
    if message_type not in ("partial_transcript", "diarized_transcript"):
        single = parse_elevenlabs_event(event)
        return [single] if single is not None else []
    whole = parse_elevenlabs_event(event)
    if whole is None or not isinstance(whole, AsrUtterance):
        return []
    runs = _speaker_runs(event.get("words"))
    if len(runs) < 2:
        return [whole]
    is_final = message_type == "diarized_transcript"
    utterances: list[AsrEvent] = []
    for index, run in enumerate(runs):
        if is_final:
            utterance_id = f"{whole.utterance_id}-{index}"
        else:
            utterance_id = whole.utterance_id if index == 0 else f"{whole.utterance_id}-{index}"
        utterances.append(
            AsrUtterance(
                utterance_id=utterance_id,
                speaker_id=run.speaker_id,
                speaker_label=_label(run.speaker_id),
                start_ms=run.start_ms,
                end_ms=max(run.start_ms, run.end_ms),
                text=run.text,
                is_final=is_final,
            )
        )
    return utterances


class _Run:
    """Consecutive words from one speaker."""

    def __init__(self, speaker_id: str) -> None:
        self.speaker_id = speaker_id
        self.tokens: list[str] = []
        self.spoken = 0
        self.start_ms = 0
        self.end_ms = 0
        self.saw_start = False

    def add(self, token: str, start: object, end: object, *, spoken: bool) -> None:
        self.tokens.append(token)
        if spoken:
            self.spoken += 1
        if isinstance(start, (int, float)) and not self.saw_start:
            self.start_ms = _seconds_to_ms(start)
            self.saw_start = True
        if isinstance(end, (int, float)):
            self.end_ms = _seconds_to_ms(end)

    def absorb(self, other: "_Run") -> None:
        self.tokens.extend(other.tokens)
        self.spoken += other.spoken
        if other.end_ms:
            self.end_ms = other.end_ms
        if not self.saw_start and other.saw_start:
            self.start_ms, self.saw_start = other.start_ms, True

    @property
    def text(self) -> str:
        # Scribe may send spaces as their own tokens. If it does, the tokens already
        # carry their spacing; if it does not, words are joined with one space.
        if any(not token.strip() for token in self.tokens):
            return "".join(self.tokens).strip()
        return " ".join(token.strip() for token in self.tokens).strip()


# A run this short is more often a diarization flicker than a real turn, and too
# short to triage. It stays with the speaker before it.
_MIN_RUN_WORDS = 2


def _speaker_runs(words: object) -> list[_Run]:
    if not isinstance(words, list):
        return []
    runs: list[_Run] = []
    for word in words:
        if not isinstance(word, dict):
            continue
        token = word.get("text")
        if not isinstance(token, str) or not token:
            continue
        spoken = bool(token.strip())
        speaker = word.get("speaker_id")
        if not spoken or not isinstance(speaker, str):
            # Spacing and unlabeled tokens stay with the current speaker.
            if runs:
                runs[-1].add(token, None, word.get("end"), spoken=spoken)
                continue
            speaker = speaker if isinstance(speaker, str) else "unknown"
        if not runs or runs[-1].speaker_id != speaker:
            runs.append(_Run(speaker))
        runs[-1].add(token, word.get("start"), word.get("end"), spoken=spoken)
    merged: list[_Run] = []
    for run in runs:
        if merged and (run.spoken < _MIN_RUN_WORDS or merged[-1].speaker_id == run.speaker_id):
            merged[-1].absorb(run)
        else:
            merged.append(run)
    return [run for run in merged if run.text]


def _utterance_from_words(event: dict[str, object], *, utterance_id: str, is_final: bool) -> AsrUtterance | None:
    text = event.get("text")
    if not isinstance(text, str) or not text.strip():
        return None
    words = event.get("words")
    speaker_id = "unknown"
    start_ms = 0
    end_ms = 0
    saw_start = False
    if isinstance(words, list):
        for word in words:
            if not isinstance(word, dict):
                continue
            raw_speaker = word.get("speaker_id")
            if isinstance(raw_speaker, str) and speaker_id == "unknown":
                speaker_id = raw_speaker
            # Scribe word times are seconds, matching batch transcription.
            start = word.get("start")
            end = word.get("end")
            if isinstance(start, (int, float)) and not saw_start:
                start_ms = _seconds_to_ms(start)
                saw_start = True
            if isinstance(end, (int, float)):
                end_ms = _seconds_to_ms(end)
    if end_ms < start_ms:
        end_ms = start_ms
    label = _label(speaker_id)
    return AsrUtterance(
        utterance_id=utterance_id,
        speaker_id=speaker_id,
        speaker_label=label,
        start_ms=start_ms,
        end_ms=end_ms,
        text=text.strip(),
        is_final=is_final,
    )


def _seconds_to_ms(value: float) -> int:
    return max(0, int(float(value) * 1000))


def _label(speaker_id: str) -> str:
    if speaker_id == "unknown":
        return "Desconocido"
    if speaker_id.startswith("speaker_"):
        suffix = speaker_id.removeprefix("speaker_")
        if suffix.isdigit():
            return f"Hablante {int(suffix) + 1}"
    return speaker_id


SEND_TIMEOUT_S = 5.0


class ScribeConnection:
    """One open Scribe socket. Send audio with `send_audio`, read `events()`."""

    def __init__(self, socket: ClientConnection, secret: str) -> None:
        self._socket = socket
        self._secret = secret
        self._closing = False

    async def send_audio(self, pcm_base64: str, *, commit: bool = False, sample_rate: int = 16000) -> None:
        frame = {
            "message_type": "input_audio_chunk",
            "audio_base_64": pcm_base64,
            "commit": commit,
            "sample_rate": sample_rate,
        }
        try:
            # A stalled upstream write must not hold the client receive loop.
            await asyncio.wait_for(self._socket.send(json.dumps(frame)), timeout=SEND_TIMEOUT_S)
        except asyncio.TimeoutError:
            raise ProviderUnavailable(PROVIDER_NAME, f"audio send timed out after {SEND_TIMEOUT_S:g}s") from None
        except (ConnectionClosed, OSError) as exc:
            raise ProviderUnavailable(PROVIDER_NAME, _describe(exc, self._secret)) from exc

    async def commit(self) -> None:
        await self.send_audio("", commit=True)

    async def events(self) -> AsyncIterator[AsrEvent]:
        """Yield parsed events until the socket ends.

        Returns when this side closed the socket. Raises `ProviderUnavailable` for
        an error event, a dropped connection, or a close the server started.
        """

        try:
            async for raw in self._socket:
                if isinstance(raw, bytes):
                    continue
                try:
                    payload = json.loads(raw)
                except ValueError:
                    logger.warning("scribe sent a frame that is not JSON")
                    continue
                if not isinstance(payload, dict):
                    continue
                message_type = payload.get("message_type")
                if message_type in ERROR_MESSAGE_TYPES:
                    detail = payload.get("error")
                    text = detail if isinstance(detail, str) and detail else "no detail"
                    raise ProviderUnavailable(PROVIDER_NAME, _scrub(f"{message_type}: {text}", self._secret))
                if message_type == "warning":
                    logger.warning("scribe warning: %s", _scrub(str(payload.get("warning")), self._secret))
                    continue
                for event in parse_elevenlabs_events(payload):
                    yield event
        except ConnectionClosed as exc:
            if self._closing:
                return
            raise ProviderUnavailable(PROVIDER_NAME, _describe(exc, self._secret)) from exc
        if not self._closing:
            code = self._socket.close_code
            raise ProviderUnavailable(PROVIDER_NAME, f"connection closed by the server (code {code})")

    async def close(self) -> None:
        self._closing = True
        with contextlib.suppress(Exception):
            await self._socket.close()


class ElevenLabsScribeProvider:
    """Live socket owner: builds the URL, opens the socket, streams audio."""

    def __init__(
        self,
        api_key: str,
        model: str = "scribe_v3_live",
        language_code: str = "es",
        *,
        base_url: str = DEFAULT_BASE_URL,
        commit_strategy: str = "vad",
        open_timeout_s: float = 10.0,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.language_code = language_code
        self.base_url = base_url
        self.commit_strategy = commit_strategy
        self.open_timeout_s = open_timeout_s

    def websocket_url(self) -> str:
        params = [
            f"model_id={quote(self.model, safe='')}",
            "audio_format=pcm_16000",
            "diarize=true",
            "infer_speaker_names=true",
        ]
        if self.commit_strategy.strip():
            params.append(f"commit_strategy={quote(self.commit_strategy.strip(), safe='')}")
        if self.language_code.strip():
            params.append(f"language_code={quote(self.language_code.strip(), safe='')}")
        return self.base_url.rstrip("/") + REALTIME_PATH + "?" + "&".join(params)

    def input_audio_message(self, pcm_base64: str, *, commit: bool = False) -> dict[str, object]:
        return {
            "message_type": "input_audio_chunk",
            "audio_base_64": pcm_base64,
            "commit": commit,
            "sample_rate": 16000,
        }

    async def connect(self) -> ScribeConnection:
        """Open the socket. Raises `ProviderNotConfigured` or `ProviderUnavailable`."""

        if not key_configured(self.api_key):
            raise ProviderNotConfigured(PROVIDER_NAME, "ELEVENLABS_API_KEY")
        try:
            socket = await connect(
                self.websocket_url(),
                additional_headers={"xi-api-key": self.api_key.strip()},
                open_timeout=self.open_timeout_s,
                max_size=2**22,
            )
        except InvalidStatus as exc:
            raise ProviderUnavailable(PROVIDER_NAME, f"handshake rejected with HTTP {exc.response.status_code}") from exc
        except (WebSocketException, OSError, asyncio.TimeoutError) as exc:
            raise ProviderUnavailable(PROVIDER_NAME, _describe(exc, self.api_key)) from exc
        return ScribeConnection(socket, self.api_key)

    async def stream(self, audio: AsyncIterator[str] | None, *, drain_s: float = 2.0) -> AsyncIterator[AsrEvent]:
        """Send base64 PCM chunks from `audio` and yield parsed Scribe events.

        When `audio` is exhausted a final commit goes out and the socket stays
        open for `drain_s` so the last diarized turn can arrive. The caller owns
        cancellation; leaving the loop closes the socket.
        """

        if not key_configured(self.api_key):
            raise ProviderNotConfigured(PROVIDER_NAME, "ELEVENLABS_API_KEY")
        if audio is None:
            raise ValueError("audio must be an async iterator of base64 PCM chunks")
        connection = await self.connect()
        failure: list[BaseException] = []

        async def pump() -> None:
            try:
                async for chunk in audio:
                    await connection.send_audio(chunk)
                await connection.commit()
                await asyncio.sleep(drain_s)
            except ProviderUnavailable as exc:
                failure.append(exc)
            finally:
                await connection.close()

        sender = asyncio.create_task(pump(), name="scribe-stream-pump")
        try:
            async for event in connection.events():
                yield event
            if failure:
                raise failure[0]
        finally:
            sender.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await sender
            await connection.close()


def _scrub(text: str, secret: str) -> str:
    key = secret.strip()
    return text.replace(key, "***") if key else text


def _describe(exc: BaseException, secret: str) -> str:
    return _scrub(f"{type(exc).__name__}: {exc}" if str(exc) else type(exc).__name__, secret)
