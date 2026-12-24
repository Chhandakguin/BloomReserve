"""Shared pytest fixtures for BloomReserve tests."""

from __future__ import annotations

from collections.abc import Generator

from fastapi.testclient import TestClient
from pydantic import SecretStr
import pytest
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.config import Settings
from app.db.session import create_db_engine, create_session_factory, init_db
from app.main import create_app

TEST_SESSION_SECRET = "test-only-bloomreserve-hmac-secret-key-2026"


@pytest.fixture()
def test_settings() -> Settings:
    """Deterministic test Settings with an isolated signing secret."""
    return Settings(
        app_env="test",
        database_url="sqlite:///:memory:",
        session_secret_key=SecretStr(TEST_SESSION_SECRET),
        session_ttl_seconds=3600,
    )


@pytest.fixture()
def db_engine() -> Generator[Engine, None, None]:
    """Isolated in-memory SQLite engine with schema initialized per test."""
    engine = create_db_engine("sqlite:///:memory:")
    init_db(engine)
    try:
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def db_session(db_engine: Engine) -> Generator[Session, None, None]:
    """Database session bound to the isolated in-memory engine."""
    factory = create_session_factory(db_engine)
    session = factory()
    try:
        yield session
    finally:
        session.close()


@pytest.fixture()
def client(
    db_engine: Engine, test_settings: Settings
) -> Generator[TestClient, None, None]:
    """FastAPI TestClient backed by the isolated in-memory database."""
    app = create_app(engine=db_engine, settings=test_settings)
    with TestClient(app) as test_client:
        yield test_client
