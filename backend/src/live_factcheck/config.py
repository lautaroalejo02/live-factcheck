"""Process settings. Secrets come from the environment, never from the repo."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore")

    host: str = "127.0.0.1"
    port: int = 8787
    asr_provider: str = "replay"
    triage_provider: str = "mock"
    factcheck_provider: str = "mock"
    embedding_provider: str = "hashing"
    duckdb_path: str = "data/ledger.duckdb"
    rolling_window_ms: int = 60_000
    rhetoric_min_confidence: float = 0.75
    ambiguous_min_confidence: float = 0.85
    contradiction_min_confidence: float = 0.70
    factcheck_min_confidence: float = 0.40

    elevenlabs_api_key: str = ""
    typesafe_api_key: str = ""
    perplexity_api_key: str = ""
    exa_api_key: str = ""
    anthropic_api_key: str = ""
    embedding_api_key: str = ""

    triage_model: str = "jev-1.16.0"
    decider_model: str = "pplx-decider-v1.3"
    # Operator-set snapshot ids. The scaffold does not guess Anthropic aliases.
    rewrite_model: str = ""
    escalation_model: str = ""
    elevenlabs_model: str = "scribe_v3_live"
    embedding_model: str = ""


def key_configured(value: str | None) -> bool:
    return bool(value and value.strip())
