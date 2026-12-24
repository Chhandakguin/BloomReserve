"""Harvest lot endpoints (idempotent creation, workspace-scoped listing, and BR02 vision inspection)."""

from __future__ import annotations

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
from app.db.models import HarvestLot
from app.db.session import get_db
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
    """Execute 2-Gate Observational Vision Guard (BR02) outside DB locks and persist atomically."""
    # Stage 1: Authorize farmer & snapshot baseline lot version, releasing read transaction immediately.
    try:
        lot_flower_type, baseline_version = preflight_harvest_lot_inspection(
            db,
            session_ctx,
            harvest_lot_id=lot_id,
            expected_lot_version=expected_lot_version,
        )
    except DomainOperationError as exc:
        raise_http_from_domain_error(exc)

    # Stage 2: Validate image, enforce workspace rate limit, and call Groq Vision outside DB locks.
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
        )
        override_fn = request.app.dependency_overrides.get(get_vision_client)
        vision_client: VisionModelClient = (
            override_fn()
            if override_fn is not None
            else get_vision_client(request, settings)
        )
        assessment = inspect_validated_image(
            validated_img,
            lot_flower_type=lot_flower_type,
            vision_client=vision_client,
            model=settings.groq_vision_model,
            timeout_seconds=settings.groq_vision_timeout_seconds,
        )
    except VisionOperationError as exc:
        raise_http_from_vision_error(exc)

    # Stage 3: Acquire DB write lock, revalidate lot version & workspace, and persist atomically.
    try:
        updated_lot = persist_harvest_lot_vision_inspection(
            db,
            session_ctx,
            harvest_lot_id=lot_id,
            baseline_lot_version=baseline_version,
            expected_lot_version=expected_lot_version,
            assessment=assessment,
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
    )
