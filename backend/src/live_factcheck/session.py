"""One WebSocket connection and the commands it accepts.

Structure. `handle()` never runs lanes and never waits for them. Everything the
client should see goes through `emit()` into one FIFO `outbox` that `main.py`
drains with a single sender task, so frames keep their order and nothing blocks
on a slow socket write. Background tasks:

* replay (`replay`): feeds a fixture through the pipeline. Cancellable.
* Scribe reader (`scribe-reader`): reads Scribe events. Partials and the final
  `transcript.delta` of each turn go straight to the outbox. Final turns,
  speaker merges are queued for the worker. Speaker names are applied at once.
* worker (`scribe-worker`): the serial lane. Takes queued final turns and merges
  one at a time, in arrival order, and does only the cheap part: buffer, triage,
  rhetoric cards, the buffer/ledger half of a merge. It never waits for a fact-check.
* fact-check jobs (`scribe-factcheck`): the slow part of a turn (rewrite, cache,
  search, escalation, claim store, contradiction judging) and the contradiction
  recheck after a merge. They run concurrently, at most `factcheck_concurrency` at
  a time, and emit each card as soon as it is ready. Cards of different turns may
  therefore leave in a different order than the turns arrived; a card always
  follows its own turn's transcript delta.

Merge ordering rule: a merge is applied by the worker in arrival order with the
turns (buffer, ledger rows and aliases, `speakers.merged` frame), and its recheck
runs as a job afterwards. A job already in flight resolves its speaker when it
stores the claim, so a claim that finishes after the merge is stored under the
canonical id and searches the canonical speaker's claims itself.

Audio goes from `audio.chunk` to the Scribe socket inside `handle()`, which is a
quick send, so a lane run cannot hold it up either.
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import logging
import uuid
from collections.abc import Awaitable, Callable
from typing import Any

from live_factcheck.config import Settings, key_configured
from live_factcheck.fixtures import Fixture, FixtureMerge, FixtureUtterance, UnknownFixture, load_fixture
from live_factcheck.ledger import Ledger
from live_factcheck.pipeline import FactJob, LaneServices, Pipeline, services_for_fixture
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
    TranscriptDelta,
)
from live_factcheck.providers.base import (
    AsrEvent,
    AsrSpeakerMerge,
    AsrSpeakerNames,
    AsrUtterance,
    ProviderNotConfigured,
    ProviderUnavailable,
)
from live_factcheck.providers.elevenlabs import PROVIDER_NAME as SCRIBE_NAME
from live_factcheck.providers.elevenlabs import ElevenLabsScribeProvider, ScribeConnection
from live_factcheck.providers.factory import build_live_lanes

logger = logging.getLogger(__name__)

ScribeFactory = Callable[[Settings], ElevenLabsScribeProvider]
LanesFactory = Callable[[Settings], Any]


def default_scribe_factory(settings: Settings) -> ElevenLabsScribeProvider:
    return ElevenLabsScribeProvider(
        settings.elevenlabs_api_key,
        settings.elevenlabs_model,
        settings.elevenlabs_language,
    )


def services_from_lanes(lanes: Any) -> LaneServices:
    """Adapt the factory's `LiveLanes` to the pipeline's `LaneServices` (same fields)."""

    return LaneServices(
        triage=lanes.triage,
        rewriter=lanes.rewriter,
        factchecker=lanes.factchecker,
        escalator=lanes.escalator,
        embedder=lanes.embedder,
        judge=lanes.judge,
    )


class SessionEngine:
    def __init__(
        self,
        settings: Settings,
        ledger: Ledger,
        *,
        scribe_factory: ScribeFactory | None = None,
        lanes_factory: LanesFactory | None = None,
    ) -> None:
        self.settings = settings
        self.ledger = ledger
        self.pipeline = Pipeline(settings, ledger)
        self.session_id: str | None = None
        self.mode = "idle"
        self.outbox: asyncio.Queue[ServerMessage] = asyncio.Queue()
        self._scribe_factory = scribe_factory or default_scribe_factory
        self._lanes_factory = lanes_factory or build_live_lanes
        self._asr_notice_sent = False
        self._replay_task: asyncio.Task[None] | None = None
        self._connection: ScribeConnection | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._worker_task: asyncio.Task[None] | None = None
        self._work: asyncio.Queue[AsrEvent] = asyncio.Queue()
        # Slow-phase jobs in flight or waiting for a slot. `_slots` bounds how many run.
        self._jobs: set[asyncio.Task[None]] = set()
        self._slots = asyncio.Semaphore(max(1, settings.factcheck_concurrency))
        self._services: LaneServices | None = None
        self._names: dict[str, str] = {}
        # Merges seen by the reader but not yet applied by the worker. The reader
        # resolves through these so a turn after a merge never goes out under the old id.
        self._pending_aliases: dict[str, str] = {}
        self._connections_opened = 0
        self._segment_prefix = ""
        self._live_ended = False
        self._internal_error_sent = False

    # -- outbound -----------------------------------------------------------

    def emit(self, *messages: ServerMessage) -> None:
        for message in messages:
            self.outbox.put_nowait(message)

    # -- commands -----------------------------------------------------------

    async def handle(self, message: ClientMessage) -> None:
        """Run one client command. Never waits for a lane or a replay."""

        if isinstance(message, ReplayStart):
            self._start_replay(message)
        elif isinstance(message, SessionStart):
            if message.mode == "replay":
                self._start_replay(ReplayStart(session_id=message.session_id, fixture="sample_debate", pace="instant"))
            else:
                await self._start_live(message)
        elif isinstance(message, SessionStop):
            await self._stop()
        elif isinstance(message, AudioChunk):
            await self._audio(message)

    async def aclose(self) -> None:
        """Cancel every task and close the Scribe socket. Safe to call twice."""

        self._live_ended = True
        await self._cancel_replay()
        await self._teardown_live()

    # -- replay -------------------------------------------------------------

    def _busy(self) -> bool:
        return bool(self.pipeline.buffer.utterances) or self._replay_running() or self._connection is not None

    def _replay_running(self) -> bool:
        return self._replay_task is not None and not self._replay_task.done()

    def _start_replay(self, message: ReplayStart) -> None:
        if self._busy():
            self.emit(
                ErrorMessage(
                    session_id=self.session_id,
                    code="session_busy",
                    message="This socket already ran a transcript. Open a new WebSocket for another replay.",
                )
            )
            return
        self.session_id = message.session_id or _new_session_id()
        try:
            fixture = load_fixture(message.fixture)
        except UnknownFixture as exc:
            self.emit(
                ErrorMessage(session_id=self.session_id, code="unknown_fixture", message=str(exc)),
                SessionStatus(session_id=self.session_id, state="error", detail=str(exc)),
            )
            return
        self.mode = "replaying"
        self.emit(SessionStatus(session_id=self.session_id, state="replaying", detail=fixture.title))
        self._replay_task = self._spawn(
            self._run_replay(self.session_id, fixture, message.pace, services_for_fixture(fixture)),
            "replay",
        )

    async def _run_replay(self, session_id: str, fixture: Fixture, pace: str, services: LaneServices) -> None:
        try:
            async for event in self.pipeline.iter_fixture(session_id, fixture, services, pace=pace):
                self.emit(event)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.exception("replay failed")
            self.mode = "error"
            self.emit(
                ErrorMessage(session_id=session_id, code="internal_error", message=f"Replay failed: {type(exc).__name__}"),
                SessionStatus(session_id=session_id, state="error", detail="replay failed"),
            )
            return
        self.mode = "stopped"
        self.emit(SessionStatus(session_id=session_id, state="stopped", detail="replay complete"))

    async def _cancel_replay(self) -> None:
        task, self._replay_task = self._replay_task, None
        await _cancel(task)

    # -- live: start / stop -------------------------------------------------

    async def _start_live(self, message: SessionStart) -> None:
        if self._replay_running():
            self.emit(
                ErrorMessage(
                    session_id=self.session_id,
                    code="session_busy",
                    message="A replay is running on this socket. Send session.stop first.",
                )
            )
            return
        if self._connection is not None:
            self.emit(SessionStatus(session_id=self.session_id, state="listening", detail="already connected to Scribe"))
            return
        self.session_id = message.session_id or _new_session_id()
        self._live_ended = False
        self.mode = "listening"
        if not self._asr_configured():
            self.emit(SessionStatus(session_id=self.session_id, state="listening", detail="Expecting 16 kHz mono PCM."))
            return
        try:
            self._services = services_from_lanes(self._lanes_factory(self.settings))
            connection = await self._scribe_factory(self.settings).connect()
        except (ProviderNotConfigured, ProviderUnavailable) as exc:
            self._report_failure(exc)
            return
        except Exception as exc:
            logger.exception("could not start the live session")
            self._report_failure(ProviderUnavailable(SCRIBE_NAME, f"could not start: {type(exc).__name__}"))
            return
        self._connections_opened += 1
        self._segment_prefix = "" if self._connections_opened == 1 else f"c{self._connections_opened}-"
        self._connection = connection
        if self._worker_task is None or self._worker_task.done():
            self._worker_task = self._spawn(self._work_loop(), "scribe-worker")
        self._reader_task = self._spawn(self._read_scribe(connection), "scribe-reader")
        self.emit(
            SessionStatus(
                session_id=self.session_id,
                state="listening",
                detail="Connected to Scribe. Expecting 16 kHz mono PCM.",
            )
        )

    async def _stop(self) -> None:
        self._live_ended = True
        await self._cancel_replay()
        await self._teardown_live()
        self.mode = "stopped"
        self.emit(SessionStatus(session_id=self.session_id, state="stopped", detail="stopped"))

    async def _teardown_live(self) -> None:
        """Cancel the reader and worker and close the socket. Idempotent."""

        reader, self._reader_task = self._reader_task, None
        worker, self._worker_task = self._worker_task, None
        connection, self._connection = self._connection, None
        if connection is not None:
            await connection.close()
        await _cancel(reader)
        await _cancel(worker)
        # The worker is gone, so no new job can start while these are cancelled.
        jobs = list(self._jobs)
        for job in jobs:
            job.cancel()
        for job in jobs:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await job
        self._jobs.clear()
        self._work = asyncio.Queue()
        self._pending_aliases.clear()

    # -- live: audio --------------------------------------------------------

    def _asr_configured(self) -> bool:
        return self.settings.asr_provider == "elevenlabs" and key_configured(self.settings.elevenlabs_api_key)

    async def _audio(self, message: AudioChunk) -> None:
        if self._live_ended:
            # The live session already stopped or failed. The panel may still have
            # chunks in flight; one status or error was already sent for it.
            return
        if self.mode != "listening":
            self.emit(
                ErrorMessage(
                    session_id=self.session_id,
                    code="not_listening",
                    message="Send session.start with mode live before audio chunks.",
                )
            )
            return
        try:
            raw = base64.b64decode(message.pcm_base64, validate=True)
        except (binascii.Error, ValueError):
            self.emit(ErrorMessage(session_id=self.session_id, code="invalid_audio", message="pcm_base64 is not valid base64."))
            return
        if len(raw) % 2 != 0:
            self.emit(
                ErrorMessage(
                    session_id=self.session_id,
                    code="invalid_audio",
                    message="PCM length must be a multiple of 2 bytes (signed 16-bit mono).",
                )
            )
            return
        if not self._asr_configured():
            if not self._asr_notice_sent:
                self._asr_notice_sent = True
                self.emit(
                    ErrorMessage(
                        session_id=self.session_id,
                        code="provider_not_configured",
                        message="Live ASR requires ASR_PROVIDER=elevenlabs and ELEVENLABS_API_KEY. Use replay.start to test offline.",
                    )
                )
            return
        connection = self._connection
        if connection is None:
            return
        try:
            await connection.send_audio(message.pcm_base64)
        except ProviderUnavailable as exc:
            await self._fail_live(exc)
            return
        self.emit(AudioAck(session_id=self.session_id or "", seq=message.seq, accepted_bytes=len(raw)))

    # -- live: Scribe events ------------------------------------------------

    async def _read_scribe(self, connection: ScribeConnection) -> None:
        try:
            async for event in connection.events():
                self._on_scribe_event(event)
        except asyncio.CancelledError:
            raise
        except ProviderUnavailable as exc:
            await self._fail_live(exc)
        except Exception as exc:
            logger.exception("scribe reader failed")
            await self._fail_live(ProviderUnavailable(SCRIBE_NAME, f"unexpected {type(exc).__name__}"))

    def _on_scribe_event(self, event: AsrEvent) -> None:
        session_id = self.session_id or ""
        if isinstance(event, AsrUtterance):
            if event.is_final:
                event = event.model_copy(update={"utterance_id": self._segment_prefix + event.utterance_id})
            self.emit(self._delta(session_id, event))
            if event.is_final:
                self._work.put_nowait(event)
        elif isinstance(event, AsrSpeakerNames):
            self._names.update(event.names)
            self.emit(self.pipeline.apply_names(session_id, dict(event.names)))
        elif isinstance(event, AsrSpeakerMerge):
            self._pending_aliases[event.from_speaker_id] = event.to_speaker_id
            self._work.put_nowait(event)

    def _delta(self, session_id: str, event: AsrUtterance) -> TranscriptDelta:
        speaker_id = self._resolve_speaker(event.speaker_id)
        return TranscriptDelta(
            session_id=session_id,
            utterance_id=event.utterance_id,
            speaker_id=speaker_id,
            speaker_label=self._label(speaker_id, event.speaker_id, event.speaker_label),
            start_ms=event.start_ms,
            end_ms=event.end_ms,
            text=event.text,
            is_final=event.is_final,
            revision=1,
        )

    def _resolve_speaker(self, speaker_id: str) -> str:
        """Canonical id, counting merges the worker has not applied to the buffer yet."""

        seen: set[str] = set()
        while True:
            speaker_id = self.pipeline.buffer.resolve(speaker_id)
            if speaker_id in seen or speaker_id not in self._pending_aliases:
                return speaker_id
            seen.add(speaker_id)
            speaker_id = self._pending_aliases[speaker_id]

    def _label(self, canonical: str, original: str, fallback: str) -> str:
        return self._names.get(canonical) or self._names.get(original) or fallback

    async def _fail_live(self, exc: ProviderUnavailable) -> None:
        """Report an upstream failure once and stop the live session. The client socket stays open."""

        if self._live_ended:
            return
        self._live_ended = True
        self._report_failure(exc)
        connection, self._connection = self._connection, None
        if connection is not None:
            await connection.close()
        # The worker keeps going so turns already queued still get their cards. It is
        # cancelled by session.stop or when the socket closes.

    def _report_failure(self, exc: BaseException) -> None:
        self.mode = "error"
        self._live_ended = True
        message = _scrub(str(exc), self.settings.elevenlabs_api_key)
        code = "provider_not_configured" if isinstance(exc, ProviderNotConfigured) else "provider_unavailable"
        self.emit(
            ErrorMessage(session_id=self.session_id, code=code, message=message),
            SessionStatus(session_id=self.session_id, state="error", detail=message),
        )

    # -- live: worker -------------------------------------------------------

    async def _work_loop(self) -> None:
        """The serial lane: final turns and merges, one at a time, in arrival order.

        Only the cheap, order-sensitive part runs here. Anything slow is handed to
        `_launch`, so one slow fact-check never delays the next turn's triage.
        """

        while True:
            item = await self._work.get()
            try:
                await self._process(item)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("pipeline failed on a turn")
                self._report_internal(exc)

    async def _process(self, item: AsrEvent) -> None:
        services = self._services
        session_id = self.session_id
        if services is None or session_id is None:
            return
        if isinstance(item, AsrUtterance):
            canonical = self.pipeline.buffer.resolve(item.speaker_id)
            turn = FixtureUtterance(
                kind="utterance",
                utterance_id=item.utterance_id,
                speaker_id=item.speaker_id,
                speaker_label=self._label(canonical, item.speaker_id, item.speaker_label),
                start_ms=item.start_ms,
                end_ms=item.end_ms,
                text=item.text,
                is_final=True,
            )
            started = await self.pipeline.begin_utterance(session_id, turn, services)
            # The reader already sent this turn's final delta; do not send it twice.
            self.emit(
                *(
                    message
                    for message in started.messages
                    if not (isinstance(message, TranscriptDelta) and message.utterance_id == item.utterance_id)
                )
            )
            if started.fact is not None:
                job: FactJob = started.fact
                self._launch(lambda: self.pipeline.run_fact_check(job, services, self.emit_one), "fact-check")
        elif isinstance(item, AsrSpeakerMerge):
            merge = FixtureMerge(
                kind="speakers_merged",
                from_speaker_id=item.from_speaker_id,
                to_speaker_id=item.to_speaker_id,
                to_speaker_label=item.to_speaker_label or self._names.get(item.to_speaker_id),
            )
            messages, moved = self.pipeline.apply_merge(session_id, merge)
            self.emit(*messages)
            if self._pending_aliases.get(item.from_speaker_id) == item.to_speaker_id:
                del self._pending_aliases[item.from_speaker_id]
            if moved:
                self._launch(
                    lambda: self.pipeline.recheck_merged(session_id, merge, moved, services, self.emit_one),
                    "merge-recheck",
                )

    def emit_one(self, message: ServerMessage) -> None:
        self.outbox.put_nowait(message)

    def _launch(self, work: Callable[[], Awaitable[None]], what: str) -> None:
        """Run slow work as its own task, `factcheck_concurrency` at a time.

        An unexpected exception ends only this job: it is logged and reported once
        as `internal_error`, exactly as a failing turn was before, and other jobs and
        turns carry on. Cancellation (stop, disconnect) passes through.
        """

        async def run() -> None:
            async with self._slots:
                try:
                    await work()
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("%s failed on a turn", what)
                    self._report_internal(exc)

        task = self._spawn(run(), "scribe-factcheck")
        self._jobs.add(task)
        task.add_done_callback(self._jobs.discard)

    # -- plumbing -----------------------------------------------------------

    def _spawn(self, coroutine: Any, name: str) -> asyncio.Task[None]:
        task = asyncio.create_task(coroutine, name=name)
        task.add_done_callback(self._task_done)
        return task

    def _task_done(self, task: asyncio.Task[None]) -> None:
        # Safety net: the task bodies catch their own errors, but nothing may die silently.
        if task.cancelled():
            return
        exc = task.exception()
        if exc is not None:
            logger.error("background task %s died", task.get_name(), exc_info=exc)
            self._report_internal(exc)

    def _report_internal(self, exc: BaseException) -> None:
        if self._internal_error_sent:
            return
        self._internal_error_sent = True
        self.emit(
            ErrorMessage(
                session_id=self.session_id,
                code="internal_error",
                message=f"A background task failed ({type(exc).__name__}). See the backend log.",
            )
        )


async def _cancel(task: asyncio.Task[Any] | None) -> None:
    if task is None or task.done():
        return
    task.cancel()
    with contextlib.suppress(asyncio.CancelledError, Exception):
        await task


def _scrub(text: str, secret: str) -> str:
    key = secret.strip()
    return text.replace(key, "***") if key else text


def _new_session_id() -> str:
    return uuid.uuid4().hex
