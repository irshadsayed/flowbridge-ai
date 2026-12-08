"""Application settings, loaded from environment variables / a local `.env` file.

All secrets (webhook secret, LLM API key) come from the environment. Nothing
sensitive is hard-coded or committed to the repository.
"""

from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "FlowBridge AI"
    environment: str = "development"
    log_level: str = "INFO"
    log_format: str = "json"  # "json" or "console"

    database_url: str = "sqlite:///./flowbridge.db"

    # Webhook security (HMAC-SHA256 shared secret)
    webhook_secret: str = "replace-with-a-long-random-string"

    # Partner REST API client
    external_api_base_url: str = "http://127.0.0.1:8000/mock"
    external_api_timeout_seconds: float = 5.0
    external_api_max_attempts: int = 3
    external_api_backoff_seconds: float = 0.5

    # Background automation
    automation_enabled: bool = True
    automation_interval_seconds: int = 60
    stale_order_minutes: int = 15
    max_order_attempts: int = 3
    low_stock_threshold: int = 5

    # Optional LLM integration
    llm_provider: str = "none"  # "none" or "anthropic"
    anthropic_api_key: str = ""
    llm_model: str = "claude-sonnet-5-5"
    llm_timeout_seconds: float = 20.0


@lru_cache
def get_settings() -> Settings:
    return Settings()
