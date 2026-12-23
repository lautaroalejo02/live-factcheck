"""Process settings. Secrets come from the environment, never from the repo.

Settings are read from, lowest priority first: field defaults, the repo-root
`.env` (resolved from this file's location, so it works when the server is
started from `backend/`), a `.env` in the current working directory, and real
environment variables, which always win. Neither `.env` file is required.
"""

from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

# backend/src/live_factcheck/config.py -> repo root is three directories up from the package.
REPO_ROOT = Path(__file__).resolve().parents[3]


def default_env_files() -> tuple[Path, ...]:
    """Repo-root `.env`, then cwd `.env`. Later files override earlier ones."""

    repo_env = REPO_ROOT / ".env"
    cwd_env = Path.cwd() / ".env"
    if cwd_env.resolve() == repo_env.resolve():
        return (repo_env,)
    return (repo_env, cwd_env)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="ignore", env_file=default_env_files(), env_file_encoding="utf-8")

    host: str = "127.0.0.1"
    port: int = 8787
    asr_provider: str = "replay"
    # mock | jev | decider
    triage_provider: str = "mock"
    # mock | perplexity
    factcheck_provider: str = "mock"
    # hashing | perplexity | local. hashing is lexical; the other two are semantic.
    embedding_provider: str = "hashing"
    # none | decider. none never raises a contradiction card in live mode.
    contradiction_provider: str = "none"
    duckdb_path: str = "data/ledger.duckdb"
    rolling_window_ms: int = 60_000
    rhetoric_min_confidence: float = 0.75
    ambiguous_min_confidence: float = 0.85
    contradiction_min_confidence: float = 0.70
    factcheck_min_confidence: float = 0.40
    # Live mode: how many turns may be in their slow phase (rewrite, search, escalation,
    # contradiction judging) at once. Values below 1 count as 1. Replay is unaffected.
    factcheck_concurrency: int = 3
    # Most checkable claims one turn may yield (one fact card each). Values below 1 count as 1.
    max_claims_per_turn: int = 4
    # Escalate every fact-check verdict, not only the ones `should_escalate` picks.
    # Off for the live socket (latency). The offline clip tool turns it on so every
    # card it shows carries a reasoned explanation. With it on, a cached verdict that
    # never went through escalation counts as a cache miss.
    factcheck_escalate_all: bool = False

    elevenlabs_api_key: str = ""
    typesafe_api_key: str = ""
    perplexity_api_key: str = ""
    anthropic_api_key: str = ""
    openai_api_key: str = ""

    triage_model: str = "jev-1.16.0"
    decider_model: str = "pplx-decider-v1.3"
    # One base URL for Perplexity Search, Decisions (Decider), and the
    # Orchestrator chat API used when CHAT_PROVIDER=perplexity.
    perplexity_base_url: str = "https://api.perplexity.ai"
    # Path of the OpenAI-compatible Orchestrator chat endpoint under the base URL.
    perplexity_chat_path: str = "/orchestrator/v1/chat/completions"
    # Fast Search tuning. Country boosts results (ISO 3166-1 alpha-2); empty omits it.
    perplexity_search_country: str = "AR"
    perplexity_search_max_results: int = 5
    # Source priority for the fact-check lane (providers/source_priority.py).
    # Comma-separated domains, optionally `domain:tier` (official, international,
    # fact_checker, priority, government_statement, media). Empty uses the curated Argentina list;
    # a value replaces that list. Blocked domains are dropped from results.
    source_priority_domains: str = ""
    source_blocked_domains: str = ""
    # One extra search restricted to the priority domains, only when the first
    # search returned none of them. Capped by the timeout below, in seconds.
    source_priority_second_search: bool = True
    source_priority_second_search_timeout_s: float = 1.0
    # Primary-source resolution (providers/primary_source.py): after the verdict, name who
    # produced the decisive figure and look for their own document with one search restricted
    # to that institution's domain. Slow path only: the live socket never runs it (its wire has
    # no field for it), and the clip tool turns it on for its own copy of the settings.
    primary_source_resolution: bool = False
    # Chat model for the identification call. Empty uses ESCALATION_MODEL, then REWRITE_MODEL.
    primary_source_model: str = ""
    primary_source_search_timeout_s: float = 5.0
    # anthropic | openai | perplexity. All three are first-class. Default is Anthropic.
    chat_provider: str = "anthropic"
    # Operator-set snapshot ids. The scaffold does not guess vendor aliases.
    # Rewrite: a small fast model. Escalation: a reasoning-tier model.
    # With CHAT_PROVIDER=perplexity these are Orchestrator ids shaped provider/model.
    rewrite_model: str = ""
    escalation_model: str = ""
    elevenlabs_model: str = "scribe_v3_live"
    # Default demo language. Empty omits language_code and leaves detection to the vendor.
    elevenlabs_language: str = "es"
    # Batch speech-to-text model for the offline clip tool (`clip/`). The API reference
    # lists no enum; its examples use scribe_v2.
    elevenlabs_batch_model: str = "scribe_v2"
    # Speech-to-text for files in the clip tool: elevenlabs (batch Scribe, paid, diarized),
    # local (the LOCAL_ASR_ENGINE below), whisper or parakeet (Apple Silicon, free, one
    # speaker; need the asr-local extra).
    file_asr_provider: str = "elevenlabs"
    # Engine for FILE_ASR_PROVIDER=local: whisper (language forced, the default) or parakeet
    # (faster, but drifts into English on real Spanish speeches; see clip/README.md).
    local_asr_engine: str = "whisper"
    # Hugging Face id or local folder of the Whisper MLX model for the whisper engine.
    local_whisper_model: str = "mlx-community/whisper-large-v3-turbo"
    # Hugging Face id or local folder of the Parakeet MLX model for the parakeet engine.
    local_asr_model: str = "mlx-community/parakeet-tdt-0.6b-v3"
    # Model cache for the local engines. Empty uses the Hugging Face default (~/.cache/huggingface/hub).
    local_asr_cache_dir: str = ""
    # Empty picks the provider default (pplx-embed-v2-context-0.6b, or
    # sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2 for local).
    embedding_model: str = ""
    # Earlier claims below this cosine are not sent to the judge. Unset uses the
    # embedder's own default (hashing 0.20, perplexity 0.35, local 0.45).
    embedding_min_cosine: float | None = None
    # Model cache for EMBEDDING_PROVIDER=local. Empty uses fastembed's default.
    embedding_cache_dir: str = ""
    # Decider model for the contradiction judge. Empty reuses DECIDER_MODEL.
    contradiction_model: str = ""


def key_configured(value: str | None) -> bool:
    return bool(value and value.strip())
