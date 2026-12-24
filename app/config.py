"""Application configuration loaded from environment variables."""

from functools import lru_cache
import secrets
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

_PLACEHOLDER_SECRETS = frozenset(
    {
        "",
        "replace-with-strong-random-secret",
        "changeme",
        "secret",
    }
)
_EPHEMERAL_TEST_SECRET = secrets.token_hex(32)


_DEFAULT_GNANI_VACHANA_URL = "https://api.vachana.ai"
_LEGACY_MISCONFIGURED_GNANI_HOSTS = frozenset(
    {
        "api.gnani.ai",
        "indus.sarvam.ai",
        "api.sarvam.ai",
    }
)


def normalize_gnani_api_url(gnani_api_url: str) -> str:
    """Normalize Gnani Vachana REST base URL.

    Corrects blank values and known misconfigured legacy entries
    (`https://api.gnani.ai`, `https://indus.sarvam.ai/`) to
    `https://api.vachana.ai`, while preserving custom/test hosts.
    """
    raw = gnani_api_url.strip().rstrip("/")
    if not raw:
        return _DEFAULT_GNANI_VACHANA_URL
    parsed = urlparse(raw)
    host = (parsed.hostname or "").lower()
    if host in _LEGACY_MISCONFIGURED_GNANI_HOSTS:
        return _DEFAULT_GNANI_VACHANA_URL
    return raw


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
    db_schema: str | None = Field(
        default=None,
        description="Optional PostgreSQL target schema name for search_path isolation.",
    )
    db_echo: bool = False

    # Phase 1.2 signed session configuration
    session_secret_key: SecretStr = SecretStr("")
    session_ttl_seconds: int = Field(default=28800, ge=1, le=86400)
    session_cookie_name: str = "bloomreserve_session"

    # Phase 1.4 recovery proposal validity window
    recovery_proposal_ttl_seconds: int = Field(default=900, ge=1, le=86400)

    # Phase 2+ external AI / voice API keys & bounded guardrails
    groq_api_key: SecretStr = SecretStr("")
    groq_vision_model: str = "qwen/qwen3.8-27b"
    groq_vision_timeout_seconds: float = Field(default=15.0, gt=0.0, le=60.0)
    vision_max_image_bytes: int = Field(
        default=5 * 1024 * 1024, ge=1024, le=20 * 1024 * 1024
    )
    vision_min_dimension_px: int = Field(default=64, ge=16, le=4096)
    vision_max_dimension_px: int = Field(default=8192, ge=64, le=16384)
    vision_max_pixels: int = Field(default=25_000_000, ge=4096, le=100_000_000)
    vision_rate_limit_per_minute: int = Field(default=10, ge=1, le=600)
    vision_global_rate_limit_per_minute: int = Field(default=30, ge=1, le=3000)
    gnani_api_key: SecretStr = SecretStr("")
    gnani_api_url: str = _DEFAULT_GNANI_VACHANA_URL
    gnani_stt_model: str = "prisma-v3.0"
    gnani_tts_model: str = "timbre-v3.0"
    gnani_tts_voice: str = "Shivani"
    gnani_min_interval_seconds: float = Field(default=1.05, ge=0.0, le=10.0)
    sarvam_api_key: SecretStr = SecretStr("")
    sarvam_stt_model: str = "saaras:v4"
    groq_extraction_model: str = "openai/gpt-oss-20b"
    voice_max_audio_bytes: int = Field(
        default=10 * 1024 * 1024, ge=1024, le=25 * 1024 * 1024
    )
    voice_max_duration_seconds: float = Field(default=30.0, gt=0.0, le=60.0)
    voice_stt_timeout_seconds: float = Field(default=12.0, gt=0.0, le=30.0)
    voice_extraction_timeout_seconds: float = Field(default=12.0, gt=0.0, le=30.0)
    voice_tts_timeout_seconds: float = Field(default=10.0, gt=0.0, le=30.0)
    voice_total_timeout_seconds: float = Field(default=30.0, gt=0.0, le=60.0)
    voice_rate_limit_per_minute: int = Field(default=15, ge=1, le=600)
    voice_global_rate_limit_per_minute: int = Field(default=45, ge=1, le=3000)
    open_meteo_base_url: str = "https://api.open-meteo.com/v1/forecast"
    open_meteo_timeout_seconds: float = Field(default=8.0, gt=0.0, le=30.0)
    open_meteo_max_stale_minutes: int = Field(default=180, ge=5, le=1440)

    @property
    def normalized_database_url(self) -> str:
        """Return the normalized SQLAlchemy database URL."""
        return normalize_database_url(self.database_url)

    @property
    def normalized_gnani_api_url(self) -> str:
        """Return the normalized Gnani Vachana REST API base URL."""
        return normalize_gnani_api_url(self.gnani_api_url)

    def get_session_signing_key(self) -> bytes:
        """Return validated HMAC-SHA256 signing key bytes.

        Outside `test` mode, a stable configured `SESSION_SECRET_KEY` is mandatory
        (>= 32 chars in `production`, >= 16 chars in `development`, never a placeholder).
        In `test` mode, an unset key falls back to a process-ephemeral CSPRNG key.
        """
        raw = self.session_secret_key.get_secret_value().strip()
        if self.app_env == "production":
            if raw in _PLACEHOLDER_SECRETS or len(raw) < 32:
                raise RuntimeError(
                    "SESSION_SECRET_KEY must be set to a strong random secret (>= 32 chars) in production."
                )
            return raw.encode("utf-8")

        if self.app_env == "development":
            if raw in _PLACEHOLDER_SECRETS or len(raw) < 16:
                raise RuntimeError(
                    "SESSION_SECRET_KEY must be configured (>= 16 chars, non-placeholder) in development."
                )
            return raw.encode("utf-8")

        # app_env == "test"
        if raw in _PLACEHOLDER_SECRETS:
            return _EPHEMERAL_TEST_SECRET.encode("utf-8")
        if len(raw) < 16:
            raise RuntimeError(
                "SESSION_SECRET_KEY must be at least 16 characters when explicitly configured."
            )
        return raw.encode("utf-8")


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
