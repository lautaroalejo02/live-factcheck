"""FastAPI application: health check and the session WebSocket."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from pydantic import ValidationError

from live_factcheck import __version__
from live_factcheck.config import Settings
from live_factcheck.ledger import Ledger
from live_factcheck.protocol import ErrorMessage, SessionStatus, dump_message, parse_client_message
from live_factcheck.session import SessionEngine


def create_app(settings: Settings | None = None) -> FastAPI:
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
        engine = SessionEngine(settings, ledger)
        await websocket.send_json(dump_message(SessionStatus(state="idle", detail="connected")))
        try:
            while True:
                payload = await websocket.receive_json()
                try:
                    message = parse_client_message(payload)
                except ValidationError as exc:
                    error = exc.errors()[0]
                    location = ".".join(str(part) for part in error.get("loc", []))
                    await websocket.send_json(
                        dump_message(
                            ErrorMessage(
                                code="invalid_message",
                                message=f"{location}: {error.get('msg', 'invalid message')}" if location else str(error.get("msg")),
                            )
                        )
                    )
                    continue
                async for event in engine.handle(message):
                    await websocket.send_json(dump_message(event))
        except WebSocketDisconnect:
            return

    return app


app = create_app()
