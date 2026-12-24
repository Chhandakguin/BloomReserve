"""Harvest lot endpoints (idempotent creation and workspace-scoped listing)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.errors import raise_http_from_domain_error
from app.api.schemas import (
    BuyerHarvestLotResponse,
    HarvestCreateRequest,
    HarvestLotResponse,
)
from app.auth.dependencies import (
    assert_workspace_access,
    get_current_session,
    require_farmer,
)
from app.auth.tokens import SessionContext, SessionRole
from app.db.models import HarvestLot
from app.db.session import get_db
from app.services.transactions import (
    DomainOperationError,
    create_harvest_lot_idempotent,
)

router = APIRouter(prefix="/api/harvests", tags=["harvests"])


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
