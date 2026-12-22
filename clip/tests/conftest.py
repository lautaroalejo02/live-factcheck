"""Same isolation as backend/tests/conftest.py: no `.env`, no provider keys, in-memory DuckDB."""

import os

import pytest

from live_factcheck.config import Settings

Settings.model_config["env_file"] = None
_NAMES = tuple(name.upper() for name in Settings.model_fields)
for _name in _NAMES:
    os.environ.pop(_name, None)
os.environ["DUCKDB_PATH"] = ":memory:"


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for name in _NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DUCKDB_PATH", ":memory:")
