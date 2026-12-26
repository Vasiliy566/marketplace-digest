"""Application configuration via pydantic-settings."""

from pathlib import Path
from typing import Final

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_LLM_BASE_URL: Final[str] = "https://api.openai.com/v1"
DEFAULT_LLM_MODEL: Final[str] = "gpt-4o-mini"
DEFAULT_MAX_DRR_PERCENT: Final[float] = 15.0
DEFAULT_MIN_DAYS_OF_SUPPLY: Final[float] = 7.0
DEFAULT_REVENUE_DROP_PERCENT: Final[float] = 25.0
DEFAULT_MIN_ORDERS_FOR_DROP: Final[int] = 5


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables and .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    llm_api_key: SecretStr | None = None
    llm_base_url: str = DEFAULT_LLM_BASE_URL
    llm_model: str = DEFAULT_LLM_MODEL

    telegram_bot_token: SecretStr | None = None
    telegram_chat_id: str | None = None

    rule_max_drr_percent: float = Field(default=DEFAULT_MAX_DRR_PERCENT, gt=0.0, le=100.0)
    rule_min_days_of_supply: float = Field(default=DEFAULT_MIN_DAYS_OF_SUPPLY, gt=0.0)
    rule_revenue_drop_percent: float = Field(default=DEFAULT_REVENUE_DROP_PERCENT, gt=0.0, le=100.0)
    rule_min_orders_for_drop_check: int = Field(default=DEFAULT_MIN_ORDERS_FOR_DROP, ge=1)

    http_connect_timeout_sec: float = Field(default=5.0, gt=0.0)
    http_read_timeout_sec: float = Field(default=25.0, gt=0.0)
    pipeline_timeout_sec: float = Field(default=60.0, gt=0.0)
    max_concurrency: int = Field(default=8, ge=1, le=64)
    http_max_retries: int = Field(default=3, ge=1, le=10)

    sqlite_db_path: Path = Path("state/digests.sqlite3")
    prompts_dir: Path = Path("prompts")
