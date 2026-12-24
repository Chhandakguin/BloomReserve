"""FastAPI application entrypoint for BloomReserve (Phase 1.1 foundation)."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, status
from fastapi.responses import JSONResponse
from sqlalchemy import Engine

from app.config import get_settings
from app.db.session import check_db_connection, get_engine, init_db


def create_app(engine: Engine | None = None) -> FastAPI:
    """Create and configure the BloomReserve FastAPI application."""
    settings = get_settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        db_engine = engine or get_engine()
        application.state.db_engine = db_engine
        init_db(db_engine)
        yield

    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="BloomReserve — Autonomous Harvest Recovery Engine",
        lifespan=lifespan,
    )

    @application.get("/health", tags=["system"])
    def health() -> Any:
        """Liveness and database connectivity check."""
        db_engine: Engine = getattr(application.state, "db_engine", None) or (
            engine or get_engine()
        )
        try:
            check_db_connection(db_engine)
            db_status = "ok"
            http_status = status.HTTP_200_OK
        except Exception:
            db_status = "unavailable"
            http_status = status.HTTP_503_SERVICE_UNAVAILABLE

        payload = {
            "status": "ok" if db_status == "ok" else "degraded",
            "service": settings.app_name,
            "version": settings.app_version,
            "env": settings.app_env,
            "database": {
                "status": db_status,
                "dialect": db_engine.dialect.name,
            },
        }
        return JSONResponse(content=payload, status_code=http_status)

    return application


app = create_app()
