"""Settings from the environment or a .env file."""

from __future__ import annotations

from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from apiscout.logs import LogLevel


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="APISCOUT_", env_file=".env", extra="ignore")

    delay: float = Field(default=0.4, ge=0)
    max_requests: int = Field(default=60, ge=1)
    timeout: float = Field(default=20, gt=0)
    scrolls: int = Field(default=3, ge=0)
    browser: Literal["chromium", "chrome", "msedge"] = "chromium"
    user_agent: str = "apiscout/0.1"
    log_level: LogLevel = "warning"
    json_logs: bool = False
