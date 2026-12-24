"""Database engine, session factory, and schema initialization.

Supports both SQLite (local development and pytest) and PostgreSQL (Supabase deploy).
Enforces `PRAGMA foreign_keys = ON` on every SQLite connection.
"""

from __future__ import annotations

from collections.abc import Generator
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from app.config import get_settings, normalize_database_url
from app.db.base import Base


def _is_sqlite_url(database_url: str) -> bool:
    return database_url.startswith("sqlite:")


def _is_sqlite_memory_url(database_url: str) -> bool:
    return database_url in {"sqlite://", "sqlite:///:memory:"} or ":memory:" in database_url


def create_db_engine(database_url: str | None = None, *, echo: bool | None = None) -> Engine:
    """Create a SQLAlchemy Engine configured for SQLite or PostgreSQL."""
    settings = get_settings()
    url = normalize_database_url(database_url) if database_url else settings.normalized_database_url

    sql_echo = settings.db_echo if echo is None else echo
    engine_kwargs: dict[str, Any] = {"echo": sql_echo, "future": True}

    if _is_sqlite_url(url):
        engine_kwargs["connect_args"] = {"check_same_thread": False, "timeout": 10.0}
        if _is_sqlite_memory_url(url):
            engine_kwargs["poolclass"] = StaticPool
    else:
        engine_kwargs["pool_pre_ping"] = True

    engine = create_engine(url, **engine_kwargs)

    if _is_sqlite_url(url):
        is_memory = _is_sqlite_memory_url(url)

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragmas(dbapi_connection: Any, _connection_record: Any) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute("PRAGMA foreign_keys = ON")
                cursor.execute("PRAGMA busy_timeout = 10000")
                if not is_memory:
                    cursor.execute("PRAGMA journal_mode = WAL")
            finally:
                cursor.close()

    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a configured SQLAlchemy sessionmaker bound to `engine`."""
    return sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


def init_db(engine: Engine) -> None:
    """Create all schema tables and constraints if they do not exist."""
    # Import models to ensure all tables are registered on Base.metadata.
    import app.db.models  # noqa: F401

    Base.metadata.create_all(bind=engine)


def check_db_connection(engine: Engine) -> bool:
    """Verify the database responds to a lightweight connectivity probe."""
    with engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    return True


_default_engine: Engine | None = None
_default_session_factory: sessionmaker[Session] | None = None


def get_engine() -> Engine:
    """Return the process-wide default SQLAlchemy engine."""
    global _default_engine
    if _default_engine is None:
        _default_engine = create_db_engine()
    return _default_engine


def get_session_factory() -> sessionmaker[Session]:
    """Return the process-wide default sessionmaker."""
    global _default_session_factory
    if _default_session_factory is None:
        _default_session_factory = create_session_factory(get_engine())
    return _default_session_factory


def get_db() -> Generator[Session, None, None]:
    """FastAPI dependency yielding a database session per request."""
    session = get_session_factory()()
    try:
        yield session
    finally:
        session.close()
