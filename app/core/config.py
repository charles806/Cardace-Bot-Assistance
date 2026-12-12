from functools import cache
import os
from pathlib import Path
from re import fullmatch
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


def default_token_file() -> Path:
    if os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"):
        return Path("/tmp/.gmail_oauth_tokens.json")
    return Path(".gmail_oauth_tokens.json")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=Path(__file__).resolve().parents[2] / ".env",
        env_file_encoding="utf-8",
        env_ignore_empty=True,
        extra="ignore",
        hide_input_in_errors=True,
    )

    BOT_TOKEN: SecretStr = Field(min_length=1)
    OWNER_TELEGRAM_ID: int = Field(gt=0, le=2**63 - 1)
    DATABASE_URL: SecretStr = Field(min_length=1)
    APP_MODE: Literal["auto", "serverless", "worker"] = "auto"
    JOB_CONCURRENCY: int = Field(default=1, ge=1, le=32)
    JOB_MAX_ATTEMPTS: int = Field(default=3, ge=1, le=10)
    MAX_EMAILS_PER_IP: int = Field(default=3, ge=1, le=100)
    OTP_EXPIRY_MINUTES: int = Field(default=10, ge=1, le=1440)
    NETWORK_ALLOCATION_ENABLED: bool = False
    WEBHOOK_SECRET: SecretStr | None = None
    GMAIL_CLIENT_ID: str | None = None
    GMAIL_CLIENT_SECRET: SecretStr | None = None
    GMAIL_REDIRECT_URI: str | None = None
    GMAIL_TOKEN_FILE: Path = Field(default_factory=default_token_file)
    IMAP_HOST: str | None = None
    IMAP_PORT: int = Field(default=993, ge=1, le=65535)
    IMAP_USERNAME: str | None = None
    IMAP_PASSWORD: SecretStr | None = None
    DEVICE_HOST_URL: str | None = None
    DEVICE_HOST_TOKEN: SecretStr | None = None
    CARDACE_BUNDLE_ID: str = "com.cardace.app"
    CARDACE_REFERRAL_CODE: SecretStr | None = None

    def is_serverless(self) -> bool:
        if self.APP_MODE == "serverless":
            return True
        if self.APP_MODE == "worker":
            return False
        return bool(os.getenv("VERCEL") or os.getenv("AWS_LAMBDA_FUNCTION_NAME"))

    @field_validator("WEBHOOK_SECRET")
    @classmethod
    def validate_webhook_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not fullmatch(r"[A-Za-z0-9_-]{16,256}", value.get_secret_value()):
            raise ValueError("Invalid webhook secret format")
        return value

    @field_validator("DATABASE_URL")
    @classmethod
    def require_postgres(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value().startswith(("postgresql://", "postgres://")):
            raise ValueError("DATABASE_URL must be a PostgreSQL connection URL")
        return value

    def webhook_secret(self) -> str:
        if self.WEBHOOK_SECRET is None:
            raise ValueError("WEBHOOK_SECRET is required for webhook mode")
        return self.WEBHOOK_SECRET.get_secret_value()


@cache
def get_settings() -> Settings:
    return Settings()
