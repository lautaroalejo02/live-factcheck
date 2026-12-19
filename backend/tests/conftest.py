"""Test isolation from the operator's machine.

The backend loads the repo-root `.env` and a cwd `.env` by default. A filled
`.env` (real keys, live provider names) must not change what pytest sees, and
no test may reach a vendor. Disable `.env` loading for every `Settings()` built
during tests and clear every environment variable a `Settings` field reads.
This runs at import time, before any test module builds an app.
"""

import os

import pytest

from live_factcheck.config import Settings

Settings.model_config["env_file"] = None

_SETTING_ENV_NAMES = tuple(name.upper() for name in Settings.model_fields)

for _name in _SETTING_ENV_NAMES:
    os.environ.pop(_name, None)

# Importing `live_factcheck.main` builds the module-level app, which opens the
# ledger. Point it at memory so pytest never touches (or waits on a lock for)
# the operator's `data/ledger.duckdb`, which a running backend holds open.
os.environ["DUCKDB_PATH"] = ":memory:"


@pytest.fixture(autouse=True)
def _isolated_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(Settings.model_config, "env_file", None)
    for name in _SETTING_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DUCKDB_PATH", ":memory:")
