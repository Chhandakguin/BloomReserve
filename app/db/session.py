"""Database engine, session factory, and schema initialization.

Supported configurations and concurrency boundaries (validated via SQLAlchemy `make_url()`):
- PostgreSQL (`postgres://`, `postgresql://`, or `postgresql+psycopg://`):
  Normalized to `postgresql+psycopg://`. Full multi-connection concurrency via
  `SELECT ... FOR UPDATE`, `psycopg` v3 `prepare_threshold=None` pooler compatibility,
  optional isolated `search_path` schemas, and automatic Row-Level Security
  (`ENABLE ROW LEVEL SECURITY`) + Data API role (`PUBLIC`, `anon`, `authenticated`)
  privilege revocation.
- File-based SQLite (`sqlite:///path/to/file.db` without URI/query parameters):
  Independent OS connections with `PRAGMA foreign_keys = ON`,
  `PRAGMA busy_timeout = 10000`, `PRAGMA journal_mode = WAL`, and `BEGIN IMMEDIATE`
  write transactions.
- In-memory SQLite (`sqlite://` or `sqlite:///:memory:` without query parameters):
  Restricted to sequential single-connection unit tests via
  `QueuePool(pool_size=1, max_overflow=0, pool_timeout=0)`. Overlapping or concurrent
  checkouts fail immediately instead of silently sharing a connection and losing writes.

All alternative SQLite URI forms (e.g. `file:...?mode=memory&cache=shared&uri=true`),
SQLite query parameters, and unsupported backend/driver forms are rejected before
engine creation.
"""

from __future__ import annotations

from collections.abc import Generator
import re
from typing import Any, Literal

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import QueuePool

from app.config import get_settings, normalize_database_url
from app.db.base import Base

_PG_IDENTIFIER_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_SUPABASE_RESTRICTED_ROLES = ("anon", "authenticated")

DatabaseMode = Literal["sqlite_memory", "sqlite_file", "postgresql"]


def _validate_pg_identifier(identifier: str, label: str = "schema") -> str:
    cleaned = identifier.strip()
    if not _PG_IDENTIFIER_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid PostgreSQL {label} identifier: {identifier!r}")
    return cleaned


def parse_and_validate_database_url(database_url: str) -> tuple[URL, DatabaseMode]:
    """Parse and strictly validate a database URL using SQLAlchemy `make_url()`.

    Never includes raw URLs or credentials in error messages.
    """
    normalized = normalize_database_url(database_url)
    if not normalized:
        raise ValueError("Database URL must not be empty")

    try:
        parsed = make_url(normalized)
    except ArgumentError as exc:
        raise ValueError("Invalid database URL format") from exc

    backend = parsed.get_backend_name()
    drivername = parsed.drivername

    if backend == "sqlite":
        if drivername != "sqlite":
            raise ValueError(
                f"Unsupported SQLite driver {drivername!r}; only 'sqlite://' and "
                "'sqlite:///...' are supported."
            )
        if any(
            part is not None
            for part in (parsed.host, parsed.port, parsed.username, parsed.password)
        ):
            raise ValueError(
                "SQLite URLs must not contain host, port, or credential components."
            )
        if parsed.query:
            raise ValueError(
                "SQLite URI query parameters are not supported; use canonical "
                "'sqlite:///:memory:' for sequential tests or 'sqlite:///path/to/file.db' "
                "for file-based WAL mode."
            )

        db_path = parsed.database
        if db_path is None or db_path == ":memory:":
            return parsed, "sqlite_memory"

        stripped = db_path.strip()
        lowered = stripped.lower()
        if not stripped:
            raise ValueError(
                "Empty SQLite path ('sqlite:///') is not supported; use "
                "'sqlite:///:memory:' or an explicit file path."
            )
        if (
            ":memory:" in lowered
            or lowered.startswith("file:")
            or lowered.startswith("/file:")
            or "?" in stripped
            or "&" in stripped
        ):
            raise ValueError(
                "Alternative SQLite URI or memory forms are not supported; use canonical "
                "'sqlite:///:memory:' for sequential tests or a plain file path "
                "'sqlite:///path/to/file.db' for file-based WAL mode."
            )
        return parsed, "sqlite_file"

    if backend == "postgresql":
        if drivername != "postgresql+psycopg":
            raise ValueError(
                f"Unsupported PostgreSQL driver {drivername!r}; only 'postgresql+psycopg' "
                "(or normalized 'postgres://' / 'postgresql://') is supported."
            )
        return parsed, "postgresql"

    raise ValueError(
        f"Unsupported database backend/driver {drivername!r}; only documented SQLite "
        "and PostgreSQL ('postgresql+psycopg') configurations are supported."
    )


def create_db_engine(
    database_url: str | None = None,
    *,
    echo: bool | None = None,
    schema: str | None = None,
    pool_size: int | None = None,
    max_overflow: int | None = None,
) -> Engine:
    """Create a SQLAlchemy Engine configured for validated SQLite or PostgreSQL URLs."""
    settings = get_settings()
    raw_url = database_url if database_url is not None else settings.database_url
    parsed_url, db_mode = parse_and_validate_database_url(raw_url)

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

    if db_mode in {"sqlite_memory", "sqlite_file"}:
        engine_kwargs["connect_args"] = {"check_same_thread": False, "timeout": 10.0}
        if db_mode == "sqlite_memory":
            if (pool_size is not None and pool_size != 1) or (
                max_overflow is not None and max_overflow != 0
            ):
                raise ValueError(
                    "In-memory SQLite is restricted to sequential single-connection unit tests "
                    "(pool_size=1, max_overflow=0); use file-based SQLite WAL or PostgreSQL "
                    "for concurrent connections."
                )
            # Single-connection QueuePool with timeout=0 explicitly rejects overlapping
            # or concurrent checkouts instead of silently sharing a StaticPool connection.
            engine_kwargs["poolclass"] = QueuePool
            engine_kwargs["pool_size"] = 1
            engine_kwargs["max_overflow"] = 0
            engine_kwargs["pool_timeout"] = 0
        else:
            if pool_size is not None:
                engine_kwargs["pool_size"] = pool_size
            if max_overflow is not None:
                engine_kwargs["max_overflow"] = max_overflow
    else:
        engine_kwargs["pool_pre_ping"] = True
        # Disable psycopg v3 auto-prepared statements so both Session (:5432) and
        # Transaction (:6543) Supabase poolers work without DuplicatePreparedStatement errors.
        engine_kwargs["connect_args"] = {"prepare_threshold": None}
        if pool_size is not None:
            engine_kwargs["pool_size"] = pool_size
        if max_overflow is not None:
            engine_kwargs["max_overflow"] = max_overflow

    engine = create_engine(parsed_url, **engine_kwargs)
    setattr(engine, "_bloomreserve_schema", target_schema)

    if db_mode in {"sqlite_memory", "sqlite_file"}:
        is_memory = db_mode == "sqlite_memory"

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
