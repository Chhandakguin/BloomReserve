"""Application configuration loaded from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for BloomReserve.

    Values are read from environment variables and optionally a local `.env` file.
    Secrets must never be committed to version control.
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "BloomReserve"
    app_version: str = "0.1.0"
    app_env: Literal["development", "test", "production"] = "development"
    debug: bool = False

    # SQLite locally / in tests; PostgreSQL (e.g. Supabase ap-south-1) in production.
    database_url: str = Field(
        default="sqlite:///./bloomreserve.db",
        description="SQLAlchemy database connection URL (SQLite or PostgreSQL).",
    )
    db_echo: bool = False

    # Future phase placeholders (unused in Phase 1.1; kept optional so local dev/tests run cleanly).
    session_secret_key: str = ""
    groq_api_key: str = ""
    gnani_api_key: str = ""
    gnani_api_url: str = ""
    open_meteo_base_url: str = "https://api.open-meteo.com/v1/forecast"

    @property
    def normalized_database_url(self) -> str:
        """Normalize legacy `postgres://` URLs to SQLAlchemy's `postgresql://` scheme."""
        url = self.database_url.strip()
        if url.startswith("postgres://"):
            return "postgresql://" + url[len("postgres://") :]
        return url


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
