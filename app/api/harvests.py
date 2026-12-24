"""Harvest lot endpoints (idempotent creation, workspace-scoped listing, BR02 vision + BR03 risk)."""

from __future__ import annotations

from dataclasses import replace
import uuid

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.errors import raise_http_from_domain_error, raise_http_from_vision_error
from app.api.schemas import (
    BuyerHarvestLotResponse,
    HarvestCreateRequest,
    HarvestInspectionResponse,
    HarvestLotResponse,
)
from app.auth.dependencies import (
    assert_workspace_access,
    get_app_settings,
    get_current_session,
    require_farmer,
)
from app.auth.tokens import SessionContext, SessionRole
from app.config import Settings
from app.db.models import HarvestLot, ObservedCondition, VisionClarity
from app.db.session import get_db
from app.risk import (
    OpenMeteoWeatherClient,
    WeatherClient,
    WeatherFetchResult,
    assess_freshness_risk,
    resolve_lot_coordinates,
)
from app.services.transactions import (
    DomainOperationError,
    create_harvest_lot_idempotent,
    persist_harvest_lot_vision_inspection,
    preflight_harvest_lot_inspection,
)
from app.vision import (
    GroqVisionClient,
    SlidingWindowRateLimiter,
    VisionModelClient,
    VisionOperationError,
    inspect_validated_image,
    read_stream_bytes_bounded,
    validate_and_normalize_image,
)

router = APIRouter(prefix="/api/harvests", tags=["harvests"])

_FALLBACK_RATE_LIMITER = SlidingWindowRateLimiter()


def get_vision_rate_limiter(request: Request) -> SlidingWindowRateLimiter:
    """Resolve the app-scoped per-workspace vision rate limiter."""
    limiter: SlidingWindowRateLimiter | None = getattr(
        request.app.state, "vision_rate_limiter", None
    )
    return limiter if limiter is not None else _FALLBACK_RATE_LIMITER


def get_vision_client(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> VisionModelClient:
    """Resolve an injected VisionModelClient or construct GroqVisionClient from settings."""
    injected: VisionModelClient | None = getattr(
        request.app.state, "vision_client", None
    )
    if injected is not None:
        return injected
    return GroqVisionClient.from_settings(settings)


def get_weather_client(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> WeatherClient:
    """Resolve an injected WeatherClient or construct OpenMeteoWeatherClient from settings."""
    injected: WeatherClient | None = getattr(
        request.app.state, "weather_client", None
    )
    if injected is not None:
        return injected
    return OpenMeteoWeatherClient(base_url=settings.open_meteo_base_url)


@router.post("", response_model=HarvestLotResponse)
def create_harvest(
    payload: HarvestCreateRequest,
    response: Response,
    session_ctx: SessionContext = Depends(require_farmer),
    db: Session = Depends(get_db),
) -> HarvestLotResponse:
    try:
        lot, created = create_harvest_lot_idempotent(
            db,
            session_ctx,
            client_request_id=payload.client_request_id,
            flower_type=payload.flower_type,
            total_kg=payload.total_kg,
            storage_condition=payload.storage_condition,
            harvested_at=payload.harvested_at,
            district=payload.district,
            lat=payload.lat,
            lng=payload.lng,
            min_acceptable_price_per_kg=payload.min_acceptable_price_per_kg,
            fallback_net_per_kg=payload.fallback_net_per_kg,
        )
    except DomainOperationError as exc:
        raise_http_from_domain_error(exc)

    response.status_code = (
        status.HTTP_201_CREATED if created else status.HTTP_200_OK
    )
    return HarvestLotResponse.from_orm_lot(lot)


def _serialize_lot_for_session(
    lot: HarvestLot, session_ctx: SessionContext
) -> HarvestLotResponse | BuyerHarvestLotResponse:
    if session_ctx.role == SessionRole.BUYER:
        return BuyerHarvestLotResponse.from_orm_lot(lot)
    return HarvestLotResponse.from_orm_lot(lot)


@router.get("", response_model=list[HarvestLotResponse | BuyerHarvestLotResponse])
def list_harvests(
    session_ctx: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db),
) -> list[HarvestLotResponse | BuyerHarvestLotResponse]:
    stmt = (
        select(HarvestLot)
        .where(HarvestLot.workspace_id == session_ctx.workspace_id)
        .order_by(HarvestLot.created_at.desc())
    )
    lots = db.scalars(stmt).all()
    return [_serialize_lot_for_session(lot, session_ctx) for lot in lots]


@router.get("/{lot_id}", response_model=HarvestLotResponse | BuyerHarvestLotResponse)
def get_harvest(
    lot_id: uuid.UUID,
    session_ctx: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db),
) -> HarvestLotResponse | BuyerHarvestLotResponse:
    lot = db.get(HarvestLot, lot_id)
    if lot is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Harvest lot not found"
        )
    assert_workspace_access(session_ctx, lot.workspace_id)
    return _serialize_lot_for_session(lot, session_ctx)


@router.post(
    "/{lot_id}/inspect",
    response_model=HarvestInspectionResponse,
    status_code=status.HTTP_200_OK,
)
def inspect_harvest(
    lot_id: uuid.UUID,
    request: Request,
    image: UploadFile = File(...),
    expected_lot_version: int | None = Form(default=None, ge=1),
    session_ctx: SessionContext = Depends(require_farmer),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    rate_limiter: SlidingWindowRateLimiter = Depends(get_vision_rate_limiter),
) -> HarvestInspectionResponse:
    """Execute BR02 Vision Guard + BR03 Scientific Risk outside DB locks and persist atomically."""
    # Stage 1: Authorize farmer & snapshot lot inputs, releasing read transaction immediately.
    try:
        snapshot = preflight_harvest_lot_inspection(
            db,
            session_ctx,
            harvest_lot_id=lot_id,
            expected_lot_version=expected_lot_version,
        )
    except DomainOperationError as exc:
        raise_http_from_domain_error(exc)

    # Stage 2: Validate image, enforce workspace rate limit, and call Groq Vision + Open-Meteo outside DB locks.
    try:
        raw_bytes = read_stream_bytes_bounded(
            image.file,
            max_bytes=settings.vision_max_image_bytes,
        )
        validated_img = validate_and_normalize_image(
            raw_bytes,
            declared_content_type=image.content_type,
            max_bytes=settings.vision_max_image_bytes,
            min_dimension_px=settings.vision_min_dimension_px,
            max_dimension_px=settings.vision_max_dimension_px,
            max_pixels=settings.vision_max_pixels,
        )
        rate_limiter.check_and_record(
            session_ctx.workspace_id,
            max_requests=settings.vision_rate_limit_per_minute,
            global_max_requests=settings.vision_global_rate_limit_per_minute,
        )
        override_vision_fn = request.app.dependency_overrides.get(get_vision_client)
        vision_client: VisionModelClient = (
            override_vision_fn()
            if override_vision_fn is not None
            else get_vision_client(request, settings)
        )
        assessment = inspect_validated_image(
            validated_img,
            lot_flower_type=snapshot.flower_type,
            vision_client=vision_client,
            model=settings.groq_vision_model,
            timeout_seconds=settings.groq_vision_timeout_seconds,
        )
    except VisionOperationError as exc:
        raise_http_from_vision_error(exc)

    resolved_lat, resolved_lng, coord_src = resolve_lot_coordinates(
        snapshot.lat, snapshot.lng, snapshot.district
    )
    if (
        assessment.observed_condition in (ObservedCondition.REJECTED, ObservedCondition.UNCERTAIN)
        or assessment.vision_gate1_is_flower is not True
        or assessment.vision_gate2_clarity != VisionClarity.SUFFICIENT
    ):
        weather_result = WeatherFetchResult(
            status="skipped_vision_abstained",
            coordinate_source=coord_src,
            latitude=resolved_lat,
            longitude=resolved_lng,
            detail="Live weather lookup skipped because visual inspection rejected or abstained.",
        )
    elif resolved_lat is None or resolved_lng is None:
        weather_result = WeatherFetchResult(
            status="unavailable_no_location",
            coordinate_source="none",
            detail="Harvest lot has no coordinates or recognized district for Open-Meteo lookup.",
        )
    else:
        override_weather_fn = request.app.dependency_overrides.get(get_weather_client)
        weather_client: WeatherClient = (
            override_weather_fn()
            if override_weather_fn is not None
            else get_weather_client(request, settings)
        )
        raw_weather = weather_client.fetch_current(
            lat=resolved_lat,
            lng=resolved_lng,
            timeout_seconds=settings.open_meteo_timeout_seconds,
            max_stale_minutes=settings.open_meteo_max_stale_minutes,
        )
        weather_result = replace(raw_weather, coordinate_source=coord_src)

    risk_assessment = assess_freshness_risk(
        flower_type=snapshot.flower_type,
        storage_condition=snapshot.storage_condition,
        vision=assessment,
        weather_result=weather_result,
    )

    # Stage 3: Acquire DB write lock, revalidate lot version & workspace, and persist atomically.
    try:
        updated_lot = persist_harvest_lot_vision_inspection(
            db,
            session_ctx,
            harvest_lot_id=lot_id,
            baseline_lot_version=snapshot.version,
            expected_lot_version=expected_lot_version,
            assessment=assessment,
            risk_assessment=risk_assessment,
        )
    except DomainOperationError as exc:
        raise_http_from_domain_error(exc)

    return HarvestInspectionResponse(
        harvest_lot=HarvestLotResponse.from_orm_lot(updated_lot),
        vision_gate1_is_flower=assessment.vision_gate1_is_flower,
        vision_gate2_clarity=assessment.vision_gate2_clarity,
        observed_condition=assessment.observed_condition,
        detected_flower_type=assessment.detected_flower_type,
        flower_name_bn=assessment.flower_name_bn,
        lot_flower_mismatch=assessment.lot_flower_mismatch,
        visual_notes_en=assessment.visual_notes_en,
        visual_notes_bn=assessment.visual_notes_bn,
        abstained=assessment.abstained,
        abstention_reason=assessment.abstention_reason,
        visual_cues=assessment.sanitized_cues,
        provider_model=assessment.provider_model,
        provider_latency_ms=assessment.provider_latency_ms,
        freshness_risk=risk_assessment.freshness_risk,
        weather_temp_c=risk_assessment.weather_temp_c,
        weather_humidity_pct=risk_assessment.weather_humidity_pct,
        weather_rain_mm=risk_assessment.weather_rain_mm,
        risk_summary_en=risk_assessment.risk_summary_en,
        risk_summary_bn=risk_assessment.risk_summary_bn,
        risk_assumptions=risk_assessment.risk_assumptions_json,
    )
