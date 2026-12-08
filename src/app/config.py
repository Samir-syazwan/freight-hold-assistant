"""Application settings, loaded from environment variables / .env."""
from datetime import date
from functools import lru_cache
from pathlib import Path

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parents[2]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=PROJECT_ROOT / ".env", extra="ignore")

    app_env: str = "dev"
    app_secret_key: SecretStr = SecretStr("change-me")
    log_level: str = "INFO"

    postgres_user: str = "fha"
    postgres_password: SecretStr = SecretStr("change-me")
    postgres_db: str = "freight_hold"
    postgres_host: str = "127.0.0.1"
    postgres_port: int = 5433

    exports_dir: Path = PROJECT_ROOT / "exports"
    company_files_dir: Path = PROJECT_ROOT / "company_files"
    data_dir: Path = PROJECT_ROOT / "data"

    scenario_today: date = date(2026, 11, 20)

    # Privacy gateway: Fernet key encrypts vault values; HMAC key makes tokens
    # deterministic without revealing the value.
    pii_vault_key: SecretStr | None = None
    pii_hmac_key: SecretStr | None = None

    # RAG: local embeddings through Ollama (no data leaves the machine)
    embedding_provider: str = "ollama"
    embedding_model: str = "bge-m3"
    ollama_base_url: str = "http://127.0.0.1:11434"
    chroma_dir: Path = PROJECT_ROOT / "index" / "chroma"
    # Answer gate (values derived on the dev split, see docs/rag_comparison.md):
    # answer if semantic >= rag_min_score, or (semantic >= rag_low_score and BM25 >= rag_bm25_min); else "no match".
    rag_min_score: float = 0.555
    rag_low_score: float = 0.458
    rag_bm25_min: float = 7.14
    rag_bm25_only_min: float = 7.59   # BM25-only threshold from the dev split (degraded mode)
    public_base_url: str = "http://127.0.0.1:8010"

    # Telegram: same code for the simulator and real Telegram (change the base URL + token)
    telegram_bot_token: SecretStr = SecretStr("simulator-token")
    telegram_api_base: str = "http://127.0.0.1:8082"

    # Drafting LLM (local by default: customer text never leaves the machine)
    llm_provider: str = "ollama"
    llm_model: str = "qwen3.5:4b"
    llm_timeout_s: float = 120.0

    # Load management (README 6): Redis for limits/caches/breaker; PostgreSQL stays the source of truth
    redis_url: str = "redis://127.0.0.1:6390/0"
    rate_login_per_ip_per_min: int = 10
    rate_api_per_user_per_min: int = 120
    rate_drafts_per_chat_per_10min: int = 5
    llm_max_concurrency: int = 1          # one 4 GB GPU -> one model call at a time
    breaker_failures: int = 3             # model failures within breaker_window_s open the circuit
    breaker_window_s: int = 60
    breaker_cooldown_s: int = 120
    cache_ttl_s: int = 600

    # Retention (Privacy Design Note s8): raw customer text of finished tickets, AI traces
    retention_raw_text_days: int = 365
    retention_trace_days: int = 365

    # Notifications (README 4.5)
    review_reminder_minutes: int = 120
    smtp_host: str = "127.0.0.1"
    smtp_port: int = 1026
    smtp_from: str = "freight-hold-assistant@selatbestari.test"
    staff_ui_url: str = "http://127.0.0.1:8501"

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+psycopg://{self.postgres_user}:"
            f"{self.postgres_password.get_secret_value()}@"
            f"{self.postgres_host}:{self.postgres_port}/{self.postgres_db}"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
