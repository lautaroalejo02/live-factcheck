"""Shared pieces for the live-session tests: a fake Scribe server, stub lanes, a real backend.

Everything runs on one event loop inside `asyncio.run`, so tests need no plugin and
every wait has a timeout. Nothing here talks to a vendor: the fake Scribe server
listens on 127.0.0.1 with an ephemeral port.
"""

from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from http import HTTPStatus
from typing import Any

import uvicorn
from websockets.asyncio.client import ClientConnection, connect
from websockets.asyncio.server import Server, ServerConnection, serve

from live_factcheck.config import Settings
from live_factcheck.main import create_app
from live_factcheck.protocol import SourceLink
from live_factcheck.providers.base import (
    ClaimRewriter,
    ContradictionJudge,
    ContradictionRequest,
    ContradictionResult,
    EscalationRequest,
    Escalator,
    FactChecker,
    FactCheckRequest,
    FactCheckResult,
    RewriteRequest,
    TriageDecision,
    TriageProvider,
    TriageRequest,
)
from live_factcheck.providers.elevenlabs import ElevenLabsScribeProvider
from live_factcheck.providers.embeddings import HashingEmbedder

API_KEY = "sk-test-secret-key"
TIMEOUT = 5.0
CLAIM_TEXT = "La inflación interanual está en el dos por ciento, la más baja de la historia."
OTHER_TEXT = "Gracias por la pregunta, vamos a hablar de otras cosas importantes hoy."
PCM = base64.b64encode(b"\x01\x00" * 160).decode("ascii")


class FakeScribe:
    """A local stand-in for wss://api.elevenlabs.io/v1/speech-to-text/realtime."""

    def __init__(self, *, refuse_with: HTTPStatus | None = None) -> None:
        self.refuse_with = refuse_with
        self.received: list[dict[str, Any]] = []
        self.headers: dict[str, str] = {}
        self.path = ""
        self.connected = asyncio.Event()
        self.closed = asyncio.Event()
        self.audio_seen = asyncio.Event()
        self.connections = 0
        self._connection: ServerConnection | None = None
        self._server: Server | None = None
        self.port = 0

    async def __aenter__(self) -> "FakeScribe":
        self._server = await serve(self._handler, "127.0.0.1", 0, process_request=self._process_request)
        self.port = self._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._server is not None
        self._server.close()
        await self._server.wait_closed()

    def provider(self, api_key: str = API_KEY, **kwargs: Any) -> ElevenLabsScribeProvider:
        return ElevenLabsScribeProvider(api_key, base_url=f"ws://127.0.0.1:{self.port}", **kwargs)

    def _process_request(self, connection: ServerConnection, request: Any) -> Any:
        if self.refuse_with is not None:
            return connection.respond(self.refuse_with, "refused\n")
        return None

    async def _handler(self, connection: ServerConnection) -> None:
        self.connections += 1
        self._connection = connection
        self.closed.clear()
        self.headers = {key.lower(): value for key, value in connection.request.headers.raw_items()}
        self.path = connection.request.path
        self.connected.set()
        await connection.send(json.dumps({"message_type": "session_started", "session_id": "fake", "config": {}}))
        try:
            async for raw in connection:
                frame = json.loads(raw)
                self.received.append(frame)
                if frame.get("message_type") == "input_audio_chunk" and frame.get("audio_base_64"):
                    self.audio_seen.set()
        finally:
            self.closed.set()

    async def send(self, event: dict[str, Any]) -> None:
        assert self._connection is not None
        await self._connection.send(json.dumps(event))

    async def drop(self, code: int = 1011) -> None:
        assert self._connection is not None
        await self._connection.close(code=code)

    def audio_frames(self) -> list[dict[str, Any]]:
        return [frame for frame in self.received if frame.get("message_type") == "input_audio_chunk"]


def words(text: str, speaker: str = "speaker_0", start: float = 1.0) -> list[dict[str, Any]]:
    out = []
    for index, word in enumerate(text.split()):
        out.append({"text": word, "start": start + index * 0.2, "end": start + index * 0.2 + 0.15, "speaker_id": speaker, "type": "word"})
    return out


def diarized(segment: int, text: str, speaker: str = "speaker_0", start: float = 1.0) -> dict[str, Any]:
    return {
        "message_type": "diarized_transcript",
        "segment_index": segment,
        "text": text,
        "words": words(text, speaker, start),
    }


def committed(segment: int, text: str) -> dict[str, Any]:
    return {"message_type": "committed_transcript", "segment_index": segment, "text": text}


def partial(text: str, speaker: str = "speaker_0") -> dict[str, Any]:
    return {"message_type": "partial_transcript", "text": text, "words": words(text, speaker)}


# -- stub lanes ----------------------------------------------------------------


class StubTriage(TriageProvider):
    async def triage(self, request: TriageRequest) -> TriageDecision:
        if "inflación" in request.text:
            return TriageDecision(contains_verifiable_claim=True)
        return TriageDecision.neutral()


class PassRewriter(ClaimRewriter):
    async def rewrite(self, request: RewriteRequest) -> str:
        return request.text


class StubFactChecker(FactChecker):
    """Refutes every claim. Waits on `gate` first when one is given."""

    def __init__(self, gate: asyncio.Event | None = None) -> None:
        self.gate = gate
        self.started = asyncio.Event()
        self.calls = 0

    async def check(self, request: FactCheckRequest) -> FactCheckResult:
        self.calls += 1
        self.started.set()
        if self.gate is not None:
            await self.gate.wait()
        return FactCheckResult(
            verdict="refuted",
            confidence=0.9,
            explanation="El INDEC informa otro valor.",
            sources=[SourceLink(title="INDEC", url="https://www.indec.gob.ar/")],
        )


class NoEscalation(Escalator):
    async def escalate(self, request: EscalationRequest) -> FactCheckResult:
        raise AssertionError("a confident refuted verdict must not escalate")


class NeverContradicts(ContradictionJudge):
    async def judge(self, request: ContradictionRequest) -> ContradictionResult:
        return ContradictionResult(contradicts=False, confidence=0.0, explanation="")


@dataclass
class StubLanes:
    triage: TriageProvider = field(default_factory=StubTriage)
    rewriter: ClaimRewriter = field(default_factory=PassRewriter)
    factchecker: FactChecker = field(default_factory=StubFactChecker)
    escalator: Escalator = field(default_factory=NoEscalation)
    embedder: HashingEmbedder = field(default_factory=HashingEmbedder)
    judge: ContradictionJudge = field(default_factory=NeverContradicts)


# -- backend and client ----------------------------------------------------------


class Backend:
    """The real FastAPI app on uvicorn, 127.0.0.1, ephemeral port, same event loop."""

    def __init__(
        self,
        scribe_provider: Callable[[], ElevenLabsScribeProvider] | None,
        lanes: StubLanes | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.lanes = lanes or StubLanes()
        self.settings = settings or Settings(
            duckdb_path=":memory:",
            asr_provider="elevenlabs",
            elevenlabs_api_key=API_KEY,
        )
        self._scribe_provider = scribe_provider
        self.port = 0
        self._server: uvicorn.Server | None = None
        self._task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> "Backend":
        factory = None
        if self._scribe_provider is not None:
            provider = self._scribe_provider
            factory = lambda _settings: provider()  # noqa: E731
        app = create_app(self.settings, scribe_factory=factory, lanes_factory=lambda _settings: self.lanes)
        config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", lifespan="on")
        self._server = uvicorn.Server(config)
        self._task = asyncio.create_task(self._server.serve())
        for _ in range(500):
            if self._server.started:
                break
            await asyncio.sleep(0.01)
        assert self._server.started, "uvicorn did not start"
        self.port = self._server.servers[0].sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *exc: object) -> None:
        assert self._server is not None and self._task is not None
        self._server.should_exit = True
        await asyncio.wait_for(self._task, TIMEOUT)

    async def client(self) -> "Client":
        socket = await connect(f"ws://127.0.0.1:{self.port}/ws/session")
        client = Client(socket)
        hello = await client.recv()
        assert hello["state"] == "idle"
        return client


class Client:
    def __init__(self, socket: ClientConnection) -> None:
        self.socket = socket

    async def send(self, payload: dict[str, Any]) -> None:
        await self.socket.send(json.dumps(payload))

    async def recv(self, timeout: float = TIMEOUT) -> dict[str, Any]:
        return json.loads(await asyncio.wait_for(self.socket.recv(), timeout))

    async def recv_until(self, predicate: Callable[[dict[str, Any]], bool]) -> dict[str, Any]:
        while True:
            frame = await self.recv()
            if predicate(frame):
                return frame

    async def start_live(self) -> dict[str, Any]:
        await self.send({"type": "session.start", "mode": "live"})
        return await self.recv_until(lambda frame: frame["type"] == "session.status")

    async def audio(self, seq: int) -> None:
        await self.send({"type": "audio.chunk", "seq": seq, "timestamp_ms": seq * 10, "pcm_base64": PCM})

    async def stop(self) -> None:
        await self.send({"type": "session.stop"})
        await self.recv_until(lambda frame: frame["type"] == "session.status" and frame["state"] == "stopped")

    async def close(self) -> None:
        await self.socket.close()


async def wait_for(event: asyncio.Event) -> None:
    await asyncio.wait_for(event.wait(), TIMEOUT)


async def no_live_tasks(*, connected: bool = False) -> None:
    """Fail unless every session task has finished (no leaked reader, worker, replay or sender)."""

    names = {"scribe-reader", "scribe-worker", "scribe-factcheck", "replay", "scribe-stream-pump"}
    if not connected:
        names.add("client-sender")  # the sender legitimately lives while the client socket is open

    async def _poll() -> None:
        while any(task.get_name() in names and not task.done() for task in asyncio.all_tasks()):
            await asyncio.sleep(0.01)

    try:
        await asyncio.wait_for(_poll(), TIMEOUT)
    except asyncio.TimeoutError:
        leaked = [task.get_name() for task in asyncio.all_tasks() if task.get_name() in names and not task.done()]
        raise AssertionError(f"leaked tasks: {leaked}") from None


def run(scenario: Callable[[], Awaitable[None]]) -> None:
    asyncio.run(scenario())
