"""FastAPI application entrypoint for BloomReserve."""

from __future__ import annotations

from collections.abc import AsyncIterator, Generator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, status
from fastapi.responses import JSONResponse
from sqlalchemy import Engine
from sqlalchemy.orm import Session

from app.api.buyers import router as buyers_router
from app.api.harvests import router as harvests_router
from app.api.orders import router as orders_router
from app.api.recovery import router as recovery_router
from app.api.sessions import router as sessions_router
from app.api.upload_guard import MultipartUploadGuardMiddleware
from app.api.voice import router as voice_router
from app.config import Settings, get_settings
from app.db.session import (
    check_db_connection,
    create_session_factory,
    get_db,
    get_engine,
    init_db,
)
from app.risk.weather import WeatherClient
from app.vision.guard import VisionModelClient
from app.vision.rate_limit import SlidingWindowRateLimiter
from app.voice.providers import (
    ProviderPacer,
    VoiceExtractionClient,
    VoiceSTTClient,
    VoiceTTSClient,
)

_UNSET: Any = object()


def create_app(
    engine: Engine | None = None,
    settings: Settings | None = None,
    vision_client: VisionModelClient | None = None,
    weather_client: WeatherClient | None = None,
    stt_primary_client: VoiceSTTClient | None = None,
    stt_fallback_client: VoiceSTTClient | None = _UNSET,
    voice_extraction_client: VoiceExtractionClient | None = None,
    tts_client: VoiceTTSClient | None = _UNSET,
) -> FastAPI:
    """Create and configure the BloomReserve FastAPI application."""
    active_settings = settings or get_settings()

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        # Fail fast if session signing key is missing or weak for the active environment.
        active_settings.get_session_signing_key()
        db_engine = engine or get_engine()
        application.state.db_engine = db_engine
        application.state.settings = active_settings
        init_db(db_engine)
        yield

    application = FastAPI(
        title=active_settings.app_name,
        version=active_settings.app_version,
        description="BloomReserve — Autonomous Harvest Recovery Engine",
        lifespan=lifespan,
    )
    application.state.settings = active_settings
    application.state.vision_rate_limiter = SlidingWindowRateLimiter()
    application.state.vision_client = vision_client
    application.state.weather_client = weather_client
    application.state.voice_rate_limiter = SlidingWindowRateLimiter()
    application.state.gnani_pacer = ProviderPacer(
        min_interval_seconds=active_settings.gnani_min_interval_seconds
    )
    application.state.stt_primary_client = stt_primary_client
    application.state.stt_fallback_client_set = stt_fallback_client is not _UNSET
    application.state.stt_fallback_client = (
        None if stt_fallback_client is _UNSET else stt_fallback_client
    )
    application.state.voice_extraction_client = voice_extraction_client
    application.state.tts_client_set = tts_client is not _UNSET
    application.state.tts_client = None if tts_client is _UNSET else tts_client

    if engine is not None:
        injected_factory = create_session_factory(engine)

        def _override_get_db() -> Generator[Session, None, None]:
            session = injected_factory()
            try:
                yield session
            finally:
                session.close()

        application.dependency_overrides[get_db] = _override_get_db

    application.add_middleware(
        MultipartUploadGuardMiddleware,
        fastapi_app=application,
    )

    application.include_router(sessions_router)
    application.include_router(harvests_router)
    application.include_router(voice_router)
    application.include_router(buyers_router)
    application.include_router(orders_router)
    application.include_router(recovery_router)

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
            "service": active_settings.app_name,
            "version": active_settings.app_version,
            "env": active_settings.app_env,
            "database": {
                "status": db_status,
                "dialect": db_engine.dialect.name,
            },
        }
        return JSONResponse(content=payload, status_code=http_status)

    return application


app = create_app()
