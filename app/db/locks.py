"""Dialect-aware write locking primitives for SQLite and PostgreSQL (BR07, BR11).

- SQLite: Ends any prior implicit read-only transaction, expires cached ORM state,
  and acquires an immediate database write lock via `BEGIN IMMEDIATE` (eliminating
  deferred read-to-write lock upgrade deadlocks across concurrent connections).
- PostgreSQL: Ends any prior implicit read-only transaction, starts a fresh
  transaction, and locks target rows with `SELECT ... FOR UPDATE` in a strict
  global partial order (`RecoveryProposal -> Order -> HarvestLot -> Buyer` sorted by PK).
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from typing import Any, TypeVar

from sqlalchemy import Select
from sqlalchemy.orm import Session

T = TypeVar("T", bound=Any)


def is_sqlite_session(db: Session) -> bool:
    """Return True if `db` is bound to a SQLite engine."""
    return db.get_bind().dialect.name == "sqlite"


def begin_atomic_write(db: Session) -> None:
    """Start an explicit atomic write transaction (`BEGIN IMMEDIATE` on SQLite)."""
    if db.in_transaction():
        db.rollback()
    db.expire_all()

    conn = db.connection()
    if conn.dialect.name == "sqlite":
        conn.exec_driver_sql("BEGIN IMMEDIATE")


def for_update_query(stmt: Select[T], db: Session) -> Select[T]:
    """Attach `FOR UPDATE` on PostgreSQL and force `populate_existing=True` on all dialects."""
    locked = stmt.execution_options(populate_existing=True)
    if not is_sqlite_session(db):
        locked = locked.with_for_update()
    return locked


@contextmanager
def atomic_write_transaction(db: Session) -> Iterator[Session]:
    """Execute a block inside an atomic write lock, rolling back on any unhandled exception."""
    write_lock = getattr(db.get_bind(), "_bloomreserve_write_lock", None)
    guard = write_lock if write_lock is not None else nullcontext()
    with guard:
        begin_atomic_write(db)
        try:
            yield db
            db.commit()
        except Exception:
            if db.in_transaction():
                db.rollback()
            raise
