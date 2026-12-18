from fastapi.testclient import TestClient

from live_factcheck.config import Settings
from live_factcheck.main import create_app


def test_health() -> None:
    app = create_app(Settings(duckdb_path=":memory:"))
    with TestClient(app) as client:
        response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["asr_provider"] == "replay"
