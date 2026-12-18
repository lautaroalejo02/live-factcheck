"""One WebSocket connection and the commands it accepts."""

import base64
import binascii
import uuid
from collections.abc import AsyncIterator

from live_factcheck.config import Settings, key_configured
from live_factcheck.fixtures import UnknownFixture, load_fixture
from live_factcheck.ledger import Ledger
from live_factcheck.pipeline import Pipeline, services_for_fixture
from live_factcheck.protocol import (
    AudioAck,
    AudioChunk,
    ClientMessage,
    ErrorMessage,
    ReplayStart,
    ServerMessage,
    SessionStart,
    SessionStatus,
    SessionStop,
)


class SessionEngine:
    def __init__(self, settings: Settings, ledger: Ledger) -> None:
        self.settings = settings
        self.ledger = ledger
        self.pipeline = Pipeline(settings, ledger)
        self.session_id: str | None = None
        self.mode = "idle"
        self._asr_notice_sent = False

    async def handle(self, message: ClientMessage) -> AsyncIterator[ServerMessage]:
        if isinstance(message, ReplayStart):
            async for event in self._replay(message):
                yield event
            return
        if isinstance(message, SessionStart):
            if message.mode == "replay":
                async for event in self._replay(
                    ReplayStart(session_id=message.session_id, fixture="sample_debate", pace="instant")
                ):
                    yield event
                return
            self.session_id = message.session_id or _new_session_id()
            self.mode = "listening"
            yield SessionStatus(
                session_id=self.session_id,
                state="listening",
                detail="Expecting 16 kHz mono PCM. Live Scribe streaming is a Track A task.",
            )
            return
        if isinstance(message, SessionStop):
            self.mode = "stopped"
            yield SessionStatus(session_id=self.session_id, state="stopped", detail="stopped")
            return
        if isinstance(message, AudioChunk):
            async for event in self._audio(message):
                yield event

    async def _replay(self, message: ReplayStart) -> AsyncIterator[ServerMessage]:
        if self.pipeline.buffer.utterances:
            yield ErrorMessage(
                session_id=self.session_id,
                code="session_busy",
                message="This socket already ran a transcript. Open a new WebSocket for another replay.",
            )
            return
        self.session_id = message.session_id or _new_session_id()
        try:
            fixture = load_fixture(message.fixture)
        except UnknownFixture as exc:
            yield ErrorMessage(session_id=self.session_id, code="unknown_fixture", message=str(exc))
            yield SessionStatus(session_id=self.session_id, state="error", detail=str(exc))
            return
        self.mode = "replaying"
        yield SessionStatus(session_id=self.session_id, state="replaying", detail=fixture.title)
        services = services_for_fixture(fixture)
        async for event in self.pipeline.iter_fixture(
            self.session_id,
            fixture,
            services,
            pace=message.pace,
        ):
            yield event
        self.mode = "stopped"
        yield SessionStatus(session_id=self.session_id, state="stopped", detail="replay complete")

    async def _audio(self, message: AudioChunk) -> AsyncIterator[ServerMessage]:
        if self.mode != "listening":
            yield ErrorMessage(
                session_id=self.session_id,
                code="not_listening",
                message="Send session.start with mode live before audio chunks.",
            )
            return
        try:
            raw = base64.b64decode(message.pcm_base64, validate=True)
        except (binascii.Error, ValueError):
            yield ErrorMessage(session_id=self.session_id, code="invalid_audio", message="pcm_base64 is not valid base64.")
            return
        if len(raw) % 2 != 0:
            yield ErrorMessage(
                session_id=self.session_id,
                code="invalid_audio",
                message="PCM length must be a multiple of 2 bytes (signed 16-bit mono).",
            )
            return
        if self.settings.asr_provider != "elevenlabs" or not key_configured(self.settings.elevenlabs_api_key):
            if not self._asr_notice_sent:
                self._asr_notice_sent = True
                yield ErrorMessage(
                    session_id=self.session_id,
                    code="provider_not_configured",
                    message="Live ASR requires ASR_PROVIDER=elevenlabs and ELEVENLABS_API_KEY. Use replay.start to test offline.",
                )
            return
        if not self._asr_notice_sent:
            self._asr_notice_sent = True
            yield ErrorMessage(
                session_id=self.session_id,
                code="provider_not_implemented",
                message="PCM bytes are valid, but the Scribe socket is a Track A task. Nothing was transcribed.",
            )
        yield AudioAck(session_id=self.session_id or "", seq=message.seq, accepted_bytes=len(raw))


def _new_session_id() -> str:
    return uuid.uuid4().hex
