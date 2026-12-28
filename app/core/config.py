"""Application settings loaded from environment variables."""

from functools import lru_cache
import json
import re
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

from app.core.constants import (
    DEFAULT_DAILY_PUSH_TIME,
    DEFAULT_LOG_FILE,
    DEFAULT_REVIEW_INTERVALS_DAYS,
    DEFAULT_TIMEZONE,
    DEFAULT_TTS_CACHE_DIR,
    DEFAULT_TTS_VOICE_ID,
    DEFAULT_WEEKLY_REPORT_TIME,
    DEFAULT_WEEKLY_REPORT_WEEKDAY,
    SUPPORTED_LOG_LEVELS,
)

_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class Settings(BaseSettings):
    """Typed runtime settings backed by environment variables and .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "poetry-agent"
    app_env: str = "dev"
    app_debug: bool = False
    app_timezone: str = DEFAULT_TIMEZONE

    database_url: str = "sqlite:///./data/poetry_agent.db"
    admin_api_token: str = ""

    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = ""
    llm_timeout_seconds: int = Field(default=30, ge=1, le=300)
    llm_temperature: float = Field(default=0.3, ge=0.0, le=2.0)
    llm_max_tokens: int = Field(default=1200, ge=64, le=8192)
    conversation_history_limit: int = Field(default=16, ge=2, le=40)

    feishu_app_id: str = ""
    feishu_app_secret: str = ""
    feishu_verification_token: str = ""
    feishu_encrypt_key: str = ""
    feishu_bot_enabled: bool = True

    daily_push_time: str = DEFAULT_DAILY_PUSH_TIME
    daily_push_enabled: bool = True
    daily_push_max_retries: int = Field(default=3, ge=0, le=10)
    scheduler_enabled: bool = True
    scheduler_lock_file: str = "data/.scheduler.lock"

    review_intervals_days: Annotated[tuple[int, ...], NoDecode] = DEFAULT_REVIEW_INTERVALS_DAYS
    review_wrong_interval_days: int = Field(default=1, ge=1, le=7)
    review_sm2_enabled: bool = True

    weekly_report_enabled: bool = True
    weekly_report_weekday: int = Field(default=DEFAULT_WEEKLY_REPORT_WEEKDAY, ge=0, le=6)
    weekly_report_time: str = DEFAULT_WEEKLY_REPORT_TIME
    weekly_report_max_retries: int = Field(default=3, ge=0, le=10)

    tts_enabled: bool = True
    tts_provider: str = "deepseek"
    tts_api_key: str = ""
    tts_base_url: str = ""
    tts_voice_id: str = DEFAULT_TTS_VOICE_ID
    tts_timeout_seconds: int = Field(default=30, ge=1, le=180)
    tts_cache_dir: str = DEFAULT_TTS_CACHE_DIR
    daily_push_with_audio: bool = False

    log_level: str = "INFO"
    log_file: str = DEFAULT_LOG_FILE

    @field_validator("app_timezone")
    @classmethod
    def validate_timezone(cls, value: str) -> str:
        """Ensure the configured timezone is a valid IANA timezone identifier."""
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError(f"Invalid timezone: {value}") from exc
        return value

    @field_validator("review_intervals_days", mode="before")
    @classmethod
    def parse_review_intervals(cls, value: object) -> tuple[int, ...]:
        """Parse comma-separated review day intervals, JSON list, or sequence into positive ints."""
        if isinstance(value, str):
            stripped = value.strip()
            if stripped.startswith("["):
                loaded = json.loads(stripped)
                if not isinstance(loaded, list):
                    raise ValueError("review_intervals_days JSON value must be a list")
                parsed = tuple(int(v) for v in loaded)
            else:
                parts = [p.strip() for p in stripped.split(",") if p.strip()]
                parsed = tuple(int(p) for p in parts)
        elif isinstance(value, (list, tuple)):
            parsed = tuple(int(v) for v in value)
        else:
            raise ValueError("review_intervals_days must be a sequence or comma-separated string")
        if not parsed or any(d < 1 for d in parsed):
            raise ValueError("All review intervals must be >= 1 day")
        return parsed

    @field_validator("weekly_report_time")
    @classmethod
    def validate_weekly_report_time(cls, value: str) -> str:
        """Ensure weekly_report_time uses valid 24-hour HH:MM format."""
        cleaned = value.strip()
        if not _HHMM_RE.match(cleaned):
            raise ValueError(f"Invalid HH:MM time format: {value}")
        return cleaned

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, value: str) -> str:
        """Normalize and validate the log level string."""
        normalized = value.upper()
        if normalized not in SUPPORTED_LOG_LEVELS:
            raise ValueError(f"Unsupported log level: {value}")
        return normalized

    def sensitive_values(self) -> tuple[str, ...]:
        """Return non-empty secret values that must never appear in logs."""
        candidates = (
            self.admin_api_token,
            self.deepseek_api_key,
            self.tts_api_key,
            self.feishu_app_secret,
            self.feishu_verification_token,
            self.feishu_encrypt_key,
        )
        return tuple(val for val in candidates if val)


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
