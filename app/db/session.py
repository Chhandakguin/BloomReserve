"""Database engine, session factory, and schema initialization.

Supports both SQLite (local development and pytest) and PostgreSQL (Supabase deploy).
- SQLite: Enforces `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 10000`, and `WAL` mode.
- PostgreSQL: Disables `psycopg` v3 automatic server-side prepared statements for Supabase
  pooler compatibility, supports optional isolated `search_path` schemas, and enforces
  Row-Level Security (`ENABLE ROW LEVEL SECURITY`) + Data API role (`PUBLIC`, `anon`,
  `authenticated`) privilege revocation on all application tables.
"""

from __future__ import annotations

from collections.abc import Generator
import re
import sqlite3
import threading
from typing import Any
import uuid
import weakref

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

from app.config import get_settings, normalize_database_url
from app.db.base import Base

_PG_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SUPABASE_RESTRICTED_ROLES = ("anon", "authenticated")


class _SharedMemorySQLiteConnection(sqlite3.Connection):
    """SQLite connection subclass for named shared in-memory engines.

    Coordinates reader and writer transactions with an engine-scoped RLock so
    concurrent connections never hit SQLite shared-cache `SQLITE_LOCKED` table
    errors, while guaranteeing the lock is released strictly AFTER DBAPI
    `commit()`, `rollback()`, or `close()` finishes (even on exceptions).
    """

    _tx_lock: threading.RLock | None = None
    _lock_depth: int = 0

    def acquire_tx_lock(self) -> None:
        lock = self._tx_lock
        if lock is not None:
            lock.acquire()
            self._lock_depth += 1

    def release_tx_locks(self) -> None:
        lock = self._tx_lock
        if lock is None:
            self._lock_depth = 0
            return
        while self._lock_depth > 0:
            self._lock_depth -= 1
            lock.release()

    def commit(self) -> None:
        try:
            super().commit()
        finally:
            self.release_tx_locks()

    def rollback(self) -> None:
        try:
            super().rollback()
        finally:
            self.release_tx_locks()

    def close(self) -> None:
        try:
            super().close()
        finally:
            self.release_tx_locks()


def _is_sqlite_url(database_url: str) -> bool:
    return database_url.startswith("sqlite:")


def _is_sqlite_memory_url(database_url: str) -> bool:
    return database_url in {"sqlite://", "sqlite:///:memory:"} or ":memory:" in database_url


def _validate_pg_identifier(identifier: str, label: str = "schema") -> str:
    cleaned = identifier.strip()
    if not _PG_IDENTIFIER_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid PostgreSQL {label} identifier: {identifier!r}")
    return cleaned


def create_db_engine(
    database_url: str | None = None,
    *,
    echo: bool | None = None,
    schema: str | None = None,
    pool_size: int | None = None,
    max_overflow: int | None = None,
) -> Engine:
    """Create a SQLAlchemy Engine configured for SQLite or PostgreSQL."""
    settings = get_settings()
    url = (
        normalize_database_url(database_url)
        if database_url
        else settings.normalized_database_url
    )
    target_schema = (
        _validate_pg_identifier(schema)
        if schema is not None
        else (
            _validate_pg_identifier(settings.db_schema)
            if settings.db_schema
            else None
        )
    )

    sql_echo = settings.db_echo if echo is None else echo
    engine_kwargs: dict[str, Any] = {"echo": sql_echo, "future": True}
    anchor_conn: sqlite3.Connection | None = None
    tx_lock: threading.RLock | None = None
    is_sqlite = _is_sqlite_url(url)
    is_memory = is_sqlite and _is_sqlite_memory_url(url)

    if is_sqlite:
        if is_memory:
            # Give concurrent sessions independent connections to a named shared
            # in-memory SQLite database instead of sharing one StaticPool connection,
            # coordinated via a single engine-scoped transaction lock for both
            # readers and writers.
            mem_name = f"br_mem_{uuid.uuid4().hex}"
            shared_uri = f"file:{mem_name}?mode=memory&cache=shared"
            tx_lock = threading.RLock()

            def _connect_shared_memory() -> _SharedMemorySQLiteConnection:
                conn = sqlite3.connect(
                    shared_uri,
                    uri=True,
                    check_same_thread=False,
                    timeout=10.0,
                    factory=_SharedMemorySQLiteConnection,
                )
                conn._tx_lock = tx_lock
                conn._lock_depth = 0
                return conn

            anchor_conn = sqlite3.connect(
                shared_uri,
                uri=True,
                check_same_thread=False,
                timeout=10.0,
            )
            engine_kwargs["creator"] = _connect_shared_memory
            engine_kwargs["poolclass"] = QueuePool
            if pool_size is not None:
                engine_kwargs["pool_size"] = pool_size
            if max_overflow is not None:
                engine_kwargs["max_overflow"] = max_overflow
        else:
            engine_kwargs["connect_args"] = {"check_same_thread": False, "timeout": 10.0}
    else:
        engine_kwargs["pool_pre_ping"] = True
        # Disable psycopg v3 auto-prepared statements so both Session (:5432) and
        # Transaction (:6543) Supabase poolers work without DuplicatePreparedStatement errors.
        engine_kwargs["connect_args"] = {"prepare_threshold": None}
        if pool_size is not None:
            engine_kwargs["pool_size"] = pool_size
        if max_overflow is not None:
            engine_kwargs["max_overflow"] = max_overflow

    engine = create_engine("sqlite://" if is_memory else url, **engine_kwargs)
    setattr(engine, "_bloomreserve_schema", target_schema)

    if is_sqlite:
        if is_memory and anchor_conn is not None and tx_lock is not None:
            setattr(engine, "_bloomreserve_sqlite_shared_memory", True)
            setattr(engine, "_bloomreserve_tx_lock", tx_lock)
            setattr(engine, "_bloomreserve_anchor_conn", anchor_conn)
            finalizer = weakref.finalize(engine, anchor_conn.close)

            @event.listens_for(engine, "begin")
            def _acquire_shared_memory_tx_lock(conn: Any) -> None:
                dbapi_conn = conn.connection.dbapi_connection
                if isinstance(dbapi_conn, _SharedMemorySQLiteConnection):
                    dbapi_conn.acquire_tx_lock()

            @event.listens_for(engine, "checkin")
            def _release_on_checkin(dbapi_conn: Any, _conn_rec: Any) -> None:
                if isinstance(dbapi_conn, _SharedMemorySQLiteConnection):
                    dbapi_conn.release_tx_locks()

            @event.listens_for(engine, "invalidate")
            def _release_on_invalidate(
                dbapi_conn: Any, _conn_rec: Any, _exc: Any
            ) -> None:
                if isinstance(dbapi_conn, _SharedMemorySQLiteConnection):
                    dbapi_conn.release_tx_locks()

            @event.listens_for(engine, "engine_disposed")
            def _close_memory_anchor(_eng: Engine) -> None:
                finalizer()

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

    elif target_schema is not None:

        @event.listens_for(engine, "connect")
        def _set_postgres_search_path(
            dbapi_connection: Any, _connection_record: Any
        ) -> None:
            cursor = dbapi_connection.cursor()
            try:
                cursor.execute(f'SET search_path TO "{target_schema}"')
            finally:
                cursor.close()
            # Commit immediately so subsequent session.rollback() preserves session search_path.
            dbapi_connection.commit()

    return engine


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    """Create a configured SQLAlchemy sessionmaker bound to `engine`."""
    return sessionmaker(
        bind=engine,
        autoflush=False,
        autocommit=False,
        expire_on_commit=False,
    )


def init_db(engine: Engine, *, schema: str | None = None) -> None:
    """Create all schema tables/constraints and harden PostgreSQL RLS & privileges."""
    # Import models to ensure all tables are registered on Base.metadata.
    import app.db.models  # noqa: F401

    if engine.dialect.name != "postgresql":
        Base.metadata.create_all(bind=engine)
        return

    configured_schema = schema or getattr(engine, "_bloomreserve_schema", None)
    target_schema = (
        _validate_pg_identifier(configured_schema)
        if configured_schema is not None
        else None
    )

    with engine.begin() as conn:
        existing_restricted_roles = set(
            conn.execute(
                text(
                    "SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated')"
                )
            )
            .scalars()
            .all()
        )

        if target_schema is not None:
            conn.execute(text(f'CREATE SCHEMA IF NOT EXISTS "{target_schema}"'))
            conn.execute(text(f'SET LOCAL search_path TO "{target_schema}"'))
            conn.execute(text(f'REVOKE ALL ON SCHEMA "{target_schema}" FROM PUBLIC'))
            for role_name in _SUPABASE_RESTRICTED_ROLES:
                if role_name in existing_restricted_roles:
                    conn.execute(
                        text(
                            f'REVOKE ALL ON SCHEMA "{target_schema}" FROM "{role_name}"'
                        )
                    )

        Base.metadata.create_all(bind=conn)

        active_schema_raw = target_schema or str(
            conn.execute(text("SELECT current_schema()")).scalar_one()
        )
        active_schema = _validate_pg_identifier(active_schema_raw)

        # Harden every application table on PostgreSQL / Supabase:
        # 1) Enable Row-Level Security (default-deny with zero permissive Data API policies).
        # 2) Revoke table privileges auto-granted by Supabase default ACLs to PUBLIC/anon/authenticated.
        for table in Base.metadata.sorted_tables:
            tbl_name = _validate_pg_identifier(table.name, label="table")
            qualified = f'"{active_schema}"."{tbl_name}"'
            conn.execute(text(f"ALTER TABLE {qualified} ENABLE ROW LEVEL SECURITY"))
            conn.execute(text(f"REVOKE ALL ON TABLE {qualified} FROM PUBLIC"))
            for role_name in _SUPABASE_RESTRICTED_ROLES:
                if role_name in existing_restricted_roles:
                    conn.execute(
                        text(f'REVOKE ALL ON TABLE {qualified} FROM "{role_name}"')
                    )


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
