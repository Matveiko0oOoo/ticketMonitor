"""
Application configuration loaded from environment variables via pydantic-settings.
"""
from __future__ import annotations

import logging
from functools import lru_cache
from typing import List

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All application settings are loaded from .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
    )

    # Telegram
    bot_token: str

    # Comma-separated regular user IDs, e.g. "111111,222222"
    user_ids: str = ""

    # Single admin ID (has access to broadcast and all commands)
    admin_id: int = 0

    # Legacy: comma-separated list of all allowed user IDs
    # Used only when user_ids is empty (backward compatibility).
    admin_ids: str = ""

    # ── PostgreSQL ──────────────────────────────────────────────────────────

    db_host: str = "db"
    db_port: int = 5432
    db_user: str = "postgres"
    db_password: str = "postgres"
    db_name: str = "ticketmonitor"

    # Monitoring interval (seconds) and jitter
    parse_interval_sec: int = 60
    parse_interval_jitter: int = 25
    min_parse_interval: int = 10

    # Logging level: DEBUG or INFO
    log_level: str = "INFO"

    # HTTP request timeout in seconds
    request_timeout_sec: int = 30

    # Maximum parallel monitoring tasks per user session
    max_tasks: int = 20

    # tce.by authentication (optional — needed if seats are hidden without login)
    tce_login: str = ""
    tce_password: str = ""

    @model_validator(mode="after")
    def _backfill_from_admin_ids(self) -> "Settings":
        if not self.user_ids and self.admin_ids:
            self.user_ids = self.admin_ids
        return self

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        level = v.upper()
        if level not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            raise ValueError(f"Invalid LOG_LEVEL: {v}")
        return level

    @property
    def database_url(self) -> str:
        return (
            f"postgresql+asyncpg://{self.db_user}:{self.db_password}"
            f"@{self.db_host}:{self.db_port}/{self.db_name}"
        )

    @property
    def user_ids_list(self) -> List[int]:
        """Return regular user IDs as a list of integers."""
        if not self.user_ids:
            return []
        return [int(uid.strip()) for uid in self.user_ids.split(",") if uid.strip()]

    @property
    def all_allowed_ids(self) -> List[int]:
        """Return all allowed user IDs (regular users + admin)."""
        result = self.user_ids_list
        if self.admin_id and self.admin_id not in result:
            result.append(self.admin_id)
        return result

    @property
    def admin_ids_list(self) -> List[int]:
        """Backward-compat alias for all allowed user IDs (users + admin)."""
        return self.all_allowed_ids

    @property
    def numeric_log_level(self) -> int:
        return getattr(logging, self.log_level)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached singleton settings loader."""
    return Settings()
