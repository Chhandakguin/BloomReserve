"""Unit tests for PG-01 exclusive PostgreSQL test schema ownership invariants.

Uses safe in-memory fakes/mocks (zero network or real database mutations) to prove:
1. Pre-existing schema collision aborts with `SchemaOwnershipError` and NEVER calls `DROP SCHEMA`.
2. Connection failure prior to creation aborts and NEVER calls `DROP SCHEMA`.
3. `init_fn` or test-body failure AFTER exclusive creation cleans up ONLY the owned schema.
4. Happy path executes `CREATE SCHEMA "<name>"` WITHOUT `IF NOT EXISTS` and drops cleanly.
5. Invalid schema names are rejected before any database connection is opened.
"""

from __future__ import annotations

from contextlib import contextmanager
from typing import Any

import pytest
from sqlalchemy.exc import OperationalError, ProgrammingError

from tests.test_postgres_integration import (
    SchemaOwnershipError,
    exclusive_postgres_test_schema,
)


class _FakeScalars:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def all(self) -> list[Any]:
        return list(self._rows)


class _FakeResult:
    def __init__(self, *, rows: list[Any] | None = None, scalar: Any = None) -> None:
        self._rows = rows or []
        self._scalar = scalar

    def scalars(self) -> _FakeScalars:
        return _FakeScalars(self._rows)

    def scalar_one_or_none(self) -> Any:
        return self._scalar


class _FakeConnection:
    def __init__(self, engine: _FakeEngine) -> None:
        self._engine = engine

    def execute(self, statement: Any, params: dict[str, Any] | None = None) -> _FakeResult:
        sql = str(statement).strip()
        self._engine.executed_sql.append(sql)

        if sql.startswith("SELECT tablename FROM pg_tables"):
            return _FakeResult(rows=list(self._engine.public_tables))

        if sql.startswith("CREATE SCHEMA"):
            if self._engine.fail_create_as_duplicate:
                raise ProgrammingError(
                    sql,
                    params or {},
                    Exception('duplicate schema: schema already exists'),
                )
            self._engine.schema_exists = True
            return _FakeResult()

        if sql.startswith("DROP SCHEMA"):
            self._engine.drop_calls.append(sql)
            self._engine.schema_exists = False
            return _FakeResult()

        if "FROM information_schema.schemata" in sql:
            return _FakeResult(
                scalar=params["schema"] if (self._engine.schema_exists and params) else None
            )

        return _FakeResult()

    def commit(self) -> None:
        self._engine.commits += 1


class _FakeEngine:
    def __init__(
        self,
        *,
        fail_connect: bool = False,
        fail_create_as_duplicate: bool = False,
        public_tables: list[str] | None = None,
    ) -> None:
        self.fail_connect = fail_connect
        self.fail_create_as_duplicate = fail_create_as_duplicate
        self.public_tables = public_tables or []
        self.connect_calls = 0
        self.executed_sql: list[str] = []
        self.drop_calls: list[str] = []
        self.commits = 0
        self.schema_exists = fail_create_as_duplicate

    @contextmanager
    def connect(self):
        self.connect_calls += 1
        if self.fail_connect:
            raise OperationalError("SELECT 1", {}, Exception("connection refused"))
        yield _FakeConnection(self)


def test_existing_schema_collision_aborts_without_drop() -> None:
    engine = _FakeEngine(fail_create_as_duplicate=True)
    init_called = False

    def _init(_eng: Any, _schema: str) -> None:
        nonlocal init_called
        init_called = True

    with pytest.raises(SchemaOwnershipError, match="already exist"):
        with exclusive_postgres_test_schema(
            engine, "br_existing_shared", init_fn=_init  # type: ignore[arg-type]
        ):
            pass

    assert init_called is False
    assert engine.drop_calls == []
    assert engine.schema_exists is True
    create_sqls = [s for s in engine.executed_sql if s.startswith("CREATE SCHEMA")]
    assert create_sqls == ['CREATE SCHEMA "br_existing_shared"']
    assert all("IF NOT EXISTS" not in s for s in create_sqls)


def test_connection_failure_before_creation_does_not_drop() -> None:
    engine = _FakeEngine(fail_connect=True)

    with pytest.raises(OperationalError):
        with exclusive_postgres_test_schema(
            engine, "br_conn_fail_test", init_fn=lambda _e, _s: None  # type: ignore[arg-type]
        ):
            pass

    assert engine.drop_calls == []
    assert engine.executed_sql == []


def test_init_failure_after_exclusive_creation_drops_owned_schema() -> None:
    engine = _FakeEngine()

    def _failing_init(_eng: Any, _schema: str) -> None:
        raise RuntimeError("simulated table creation failure")

    with pytest.raises(RuntimeError, match="simulated table creation failure"):
        with exclusive_postgres_test_schema(
            engine, "br_init_fail_test", init_fn=_failing_init  # type: ignore[arg-type]
        ):
            pass

    assert engine.drop_calls == ['DROP SCHEMA IF EXISTS "br_init_fail_test" CASCADE']
    assert engine.schema_exists is False


def test_body_failure_after_exclusive_creation_drops_owned_schema() -> None:
    engine = _FakeEngine()

    with pytest.raises(AssertionError, match="simulated test failure"):
        with exclusive_postgres_test_schema(
            engine, "br_body_fail_test", init_fn=lambda _e, _s: None  # type: ignore[arg-type]
        ):
            raise AssertionError("simulated test failure")

    assert engine.drop_calls == ['DROP SCHEMA IF EXISTS "br_body_fail_test" CASCADE']
    assert engine.schema_exists is False


def test_happy_path_exclusive_create_and_cleanup() -> None:
    engine = _FakeEngine()
    initialized_schemas: list[str] = []

    def _init(_eng: Any, schema: str) -> None:
        initialized_schemas.append(schema)

    with exclusive_postgres_test_schema(
        engine, "br_owned_happy_01", init_fn=_init  # type: ignore[arg-type]
    ) as yielded_engine:
        assert yielded_engine is engine
        assert engine.schema_exists is True
        assert engine.drop_calls == []

    assert initialized_schemas == ["br_owned_happy_01"]
    create_sqls = [s for s in engine.executed_sql if s.startswith("CREATE SCHEMA")]
    assert create_sqls == ['CREATE SCHEMA "br_owned_happy_01"']
    assert engine.drop_calls == ['DROP SCHEMA IF EXISTS "br_owned_happy_01" CASCADE']
    assert engine.schema_exists is False


@pytest.mark.parametrize(
    "bad_schema",
    ["public", "pg_catalog", "br_x", "BR_UPPERCASE", 'br_bad"; DROP SCHEMA public;--', ""],
)
def test_invalid_schema_name_rejected_before_any_sql(bad_schema: str) -> None:
    engine = _FakeEngine()

    with pytest.raises(SchemaOwnershipError):
        with exclusive_postgres_test_schema(
            engine, bad_schema, init_fn=lambda _e, _s: None  # type: ignore[arg-type]
        ):
            pass

    assert engine.connect_calls == 0
    assert engine.executed_sql == []
    assert engine.drop_calls == []
