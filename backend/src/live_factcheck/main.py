"""FastAPI application: health check and the session WebSocket."""

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from live_factcheck import __version__
from live_factcheck.config import Settings
from live_factcheck.ledger import Ledger
from live_factcheck.protocol import ErrorMessage, SessionStatus, dump_message, parse_client_message
from live_factcheck.session import LanesFactory, ScribeFactory, SessionEngine

logger = logging.getLogger(__name__)


async def _send_outbox(websocket: WebSocket, engine: SessionEngine) -> None:
    """The only writer on the client socket. Frames leave in the order they were emitted."""

    try:
        while True:
            message = await engine.outbox.get()
            await websocket.send_json(dump_message(message))
    except asyncio.CancelledError:
        raise
    except Exception:
        # The client went away mid-write. The receive loop sees the disconnect and cleans up.
        logger.info("client socket closed while sending")


def create_app(
    settings: Settings | None = None,
    *,
    scribe_factory: ScribeFactory | None = None,
    lanes_factory: LanesFactory | None = None,
) -> FastAPI:
    settings = settings or Settings()
    ledger = Ledger(settings.duckdb_path)

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        app.state.settings = settings
        app.state.ledger = ledger
        yield
        ledger.close()

    app = FastAPI(title="live-factcheck", version=__version__, lifespan=lifespan)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {
            "status": "ok",
            "version": __version__,
            "asr_provider": settings.asr_provider,
            "triage_provider": settings.triage_provider,
            "factcheck_provider": settings.factcheck_provider,
        }

    @app.websocket("/ws/session")
    async def session_socket(websocket: WebSocket) -> None:
        await websocket.accept()
        engine = SessionEngine(settings, ledger, scribe_factory=scribe_factory, lanes_factory=lanes_factory)
        engine.emit(SessionStatus(state="idle", detail="connected"))
        sender = asyncio.create_task(_send_outbox(websocket, engine), name="client-sender")
        try:
            while True:
                payload = await websocket.receive_json()
                try:
                    message = parse_client_message(payload)
                except ValidationError as exc:
                    error = exc.errors()[0]
                    location = ".".join(str(part) for part in error.get("loc", []))
                    engine.emit(
                        ErrorMessage(
                            code="invalid_message",
                            message=f"{location}: {error.get('msg', 'invalid message')}" if location else str(error.get("msg")),
                        )
                    )
                    continue
                await engine.handle(message)
        except WebSocketDisconnect:
            return
        finally:
            await engine.aclose()
            sender.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await sender

    return app


app = create_app()
