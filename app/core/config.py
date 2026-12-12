from functools import cache
from pathlib import Path
from re import fullmatch

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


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
    JOB_CONCURRENCY: int = Field(default=1, ge=1, le=32)
    JOB_MAX_ATTEMPTS: int = Field(default=3, ge=1, le=10)
    MAX_EMAILS_PER_IP: int = Field(default=3, ge=1, le=100)
    OTP_EXPIRY_MINUTES: int = Field(default=10, ge=1, le=1440)
    NETWORK_ALLOCATION_ENABLED: bool = False
    WEBHOOK_SECRET: SecretStr | None = None
    GMAIL_CLIENT_ID: str | None = None
    GMAIL_CLIENT_SECRET: SecretStr | None = None
    GMAIL_REDIRECT_URI: str | None = None
    GMAIL_TOKEN_ENCRYPTION_KEY: SecretStr | None = None
    CARDACE_REFERRAL_CODE: SecretStr | None = None

    @field_validator("WEBHOOK_SECRET")
    @classmethod
    def validate_webhook_secret(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not fullmatch(r"[A-Za-z0-9_-]{16,256}", value.get_secret_value()):
            raise ValueError("Invalid webhook secret format")
        return value

    @field_validator("GMAIL_REDIRECT_URI")
    @classmethod
    def validate_gmail_redirect_uri(cls, value: str | None) -> str | None:
        if value is None:
            return None
        if not fullmatch(r"https?://[^\s]+", value):
            raise ValueError("Invalid GMAIL_REDIRECT_URI")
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
