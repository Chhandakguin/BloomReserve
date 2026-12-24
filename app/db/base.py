"""SQLAlchemy declarative base, custom portable types, and shared database helpers."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import MetaData, Numeric
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.types import TypeDecorator

# Explicit naming convention guarantees deterministic constraint names across
# SQLite and PostgreSQL (and simplifies future migrations).
NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def utcnow() -> datetime:
    """Return a timezone-aware UTC timestamp."""
    return datetime.now(timezone.utc)


class QuantizedDecimal(TypeDecorator[Decimal]):
    """Portable fixed-scale Decimal type for SQLite and PostgreSQL.

    Compiles to standard `NUMERIC(precision, scale)` in both dialects while
    rejecting values that exceed `scale` decimal places or `precision` digits
    before they reach SQLite's unscaled REAL storage.
    """

    impl = Numeric
    cache_ok = True

    def __init__(self, precision: int, scale: int) -> None:
        super().__init__(precision=precision, scale=scale)
        self.precision = precision
        self.scale = scale
        self._quantum = Decimal(10) ** (-scale)
        self._max_abs = Decimal(10) ** (precision - scale)

    def load_dialect_impl(self, dialect: Dialect) -> Any:
        return dialect.type_descriptor(Numeric(self.precision, self.scale))

    def _to_exact_decimal(self, value: Any) -> Decimal:
        if isinstance(value, Decimal):
            dec = value
        elif isinstance(value, (int, float, str)):
            try:
                dec = Decimal(str(value))
            except InvalidOperation as exc:
                raise ValueError(f"Invalid decimal value: {value!r}") from exc
        else:
            raise ValueError(f"Unsupported decimal value type: {type(value).__name__}")

        if not dec.is_finite():
            raise ValueError(f"Non-finite decimal value is not allowed: {value!r}")

        quantized = dec.quantize(self._quantum)
        if dec != quantized:
            raise ValueError(
                f"Value {dec} exceeds maximum scale of {self.scale} decimal places"
            )
        if abs(quantized) >= self._max_abs:
            raise ValueError(
                f"Value {quantized} exceeds NUMERIC({self.precision}, {self.scale}) range"
            )
        return quantized

    def process_bind_param(self, value: Any, dialect: Dialect) -> Decimal | None:
        if value is None:
            return None
        return self._to_exact_decimal(value)

    def process_result_value(self, value: Any, dialect: Dialect) -> Decimal | None:
        if value is None:
            return None
        if isinstance(value, Decimal):
            return value.quantize(self._quantum)
        return Decimal(str(value)).quantize(self._quantum)


class Base(DeclarativeBase):
    """Base class for all BloomReserve ORM models."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
