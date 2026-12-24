"""Application configuration loaded from environment variables."""

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


def normalize_database_url(database_url: str) -> str:
    """Normalize PostgreSQL URLs to use the declared `psycopg` (v3) driver.

    - `postgres://...` -> `postgresql+psycopg://...`
    - `postgresql://...` -> `postgresql+psycopg://...`
    - Explicit driver URLs (e.g. `postgresql+psycopg://...`, `postgresql+asyncpg://...`)
      and SQLite URLs are returned unchanged.
    """
    url = database_url.strip()
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


class Settings(BaseSettings):
    """Runtime settings for BloomReserve.

    Values are read from environment variables and optionally a local `.env` file.
    Secrets are typed as `SecretStr` and must never be committed to version control.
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
    session_secret_key: SecretStr = SecretStr("")
    groq_api_key: SecretStr = SecretStr("")
    gnani_api_key: SecretStr = SecretStr("")
    gnani_api_url: str = ""
    open_meteo_base_url: str = "https://api.open-meteo.com/v1/forecast"

    @property
    def normalized_database_url(self) -> str:
        """Return the normalized SQLAlchemy database URL."""
        return normalize_database_url(self.database_url)


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
