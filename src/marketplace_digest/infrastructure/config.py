"""Typed application settings via pydantic-settings with SecretStr hygiene."""

from decimal import Decimal
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

from marketplace_digest.domain.analyzer import AnalysisThresholds


class Settings(BaseSettings):
    """Runtime configuration loaded from environment variables or .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # PostgreSQL persistence
    postgres_dsn: SecretStr | None = None
    postgres_pool_min_size: int = Field(default=2, ge=1, le=50)
    postgres_pool_max_size: int = Field(default=10, ge=1, le=100)

    # Langfuse Prompt Management & Observability
    langfuse_host: str = "http://localhost:3000"
    langfuse_public_key: str | None = None
    langfuse_secret_key: SecretStr | None = None
    langfuse_prompt_label: str = "production"
    prompts_dir: Path = Path("prompts")

    # OpenAI-compatible LLM
    llm_base_url: str = "https://api.openai.com/v1"
    llm_api_key: SecretStr | None = None
    llm_model: str = "gpt-4o-mini"

    # Telegram delivery
    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None

    # Anomaly thresholds
    drr_threshold_pct: Decimal = Field(default=Decimal("15.0"), gt=Decimal(0))
    low_stock_days_threshold: Decimal = Field(default=Decimal("7.0"), gt=Decimal(0))
    revenue_drop_pct_threshold: Decimal = Field(default=Decimal("25.0"), gt=Decimal(0))

    # High-load concurrency & timeouts
    max_concurrency: int = Field(default=10, ge=1, le=100)
    http_connect_timeout_s: float = Field(default=5.0, gt=0.0)
    http_read_timeout_s: float = Field(default=25.0, gt=0.0)
    pipeline_timeout_s: float = Field(default=120.0, gt=0.0)

    def to_thresholds(self) -> AnalysisThresholds:
        return AnalysisThresholds(
            drr_pct=self.drr_threshold_pct,
            low_stock_days=self.low_stock_days_threshold,
            revenue_drop_pct=self.revenue_drop_pct_threshold,
        )
