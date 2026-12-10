from functools import cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
    )

    BOT_TOKEN: SecretStr = Field(min_length=1)
    DATABASE_URL: SecretStr = Field(min_length=1)
    WEBHOOK_SECRET: SecretStr = Field(min_length=16, max_length=256)
    CRON_SECRET: SecretStr = Field(min_length=16)
    ALLOWED_TELEGRAM_IDS: frozenset[int] = frozenset()


@cache
def get_settings() -> Settings:
    return Settings()
