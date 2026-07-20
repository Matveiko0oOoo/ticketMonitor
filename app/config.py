"""
Application configuration loaded from environment variables via pydantic-settings.
"""
from __future__ import annotations

import logging
from functools import lru_cache
from typing import List

from pydantic import field_validator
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

    # Comma-separated admin IDs, e.g. "123456,789012"
    admin_ids: str

    # Comma-separated all allowed user IDs, e.g. "111111,222222,333333"
    allowed_users: str = ""

    # Single admin ID who can send broadcasts
    admin_id: int = 0

    # Monitoring interval in seconds
    parse_interval_sec: int = 60

    # Logging level: DEBUG or INFO
    log_level: str = "INFO"

    # HTTP request timeout in seconds
    request_timeout_sec: int = 30

    # Maximum parallel monitoring tasks per user session
    max_tasks: int = 20

    # tce.by authentication (optional — needed if seats are hidden without login)
    tce_login: str = ""
    tce_password: str = ""

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        level = v.upper()
        if level not in ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"):
            raise ValueError(f"Invalid LOG_LEVEL: {v}")
        return level

    @property
    def admin_ids_list(self) -> List[int]:
        """Return admin IDs as a list of integers."""
        return [int(uid.strip()) for uid in self.admin_ids.split(",") if uid.strip()]

    @property
    def allowed_users_list(self) -> List[int]:
        """Return all allowed user IDs as a list of integers."""
        if not self.allowed_users:
            return self.admin_ids_list
        return [int(uid.strip()) for uid in self.allowed_users.split(",") if uid.strip()]

    @property
    def numeric_log_level(self) -> int:
        return getattr(logging, self.log_level)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Cached singleton settings loader."""
    return Settings()
