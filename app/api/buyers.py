"""Buyer demand & external farmer contact endpoints (BR04, BR05, BR11)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.errors import raise_http_from_domain_error
from app.api.schemas import BuyerCreateRequest, BuyerResponse, BuyerUpdateRequest
from app.auth.dependencies import get_current_session
from app.auth.tokens import SessionContext, SessionRole
from app.db.models import Buyer, BuyerType
from app.db.session import get_db
from app.services.transactions import (
    DomainOperationError,
    create_buyer_record,
    update_buyer_record,
)

router = APIRouter(prefix="/api/buyers", tags=["buyers"])


@router.post("", response_model=BuyerResponse, status_code=status.HTTP_201_CREATED)
def create_buyer(
    payload: BuyerCreateRequest,
    session_ctx: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db),
) -> BuyerResponse:
    try:
        buyer = create_buyer_record(
            db,
            session_ctx,
            name=payload.name,
            buyer_type=payload.buyer_type,
            flower_type=payload.flower_type,
            price_per_kg=payload.price_per_kg,
            variable_cost_per_kg=payload.variable_cost_per_kg,
            fixed_trip_cost=payload.fixed_trip_cost,
            max_capacity_kg=payload.max_capacity_kg,
            remaining_capacity_kg=payload.remaining_capacity_kg,
            deadline_at=payload.deadline_at,
            expires_at=payload.expires_at,
            auto_match_authorized=payload.auto_match_authorized,
            phone=payload.phone,
            distance_km=payload.distance_km,
            is_active=payload.is_active,
        )
    except DomainOperationError as exc:
        raise_http_from_domain_error(exc)
    return BuyerResponse.from_orm_buyer(buyer)


@router.get("", response_model=list[BuyerResponse])
def list_buyers(
    session_ctx: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db),
) -> list[BuyerResponse]:
    stmt = select(Buyer).where(Buyer.workspace_id == session_ctx.workspace_id)
    # Role isolation: buyers in the Buyer Portal never see the farmer's private external contacts.
    if session_ctx.role == SessionRole.BUYER:
        stmt = stmt.where(Buyer.buyer_type == BuyerType.STANDING_PLATFORM.value)
    stmt = stmt.order_by(Buyer.created_at.asc())
    buyers = db.scalars(stmt).all()
    return [BuyerResponse.from_orm_buyer(b) for b in buyers]


@router.patch("/{buyer_id}", response_model=BuyerResponse)
def update_buyer(
    buyer_id: uuid.UUID,
    payload: BuyerUpdateRequest,
    session_ctx: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db),
) -> BuyerResponse:
    updates = payload.model_dump(exclude_unset=True)
    try:
        buyer = update_buyer_record(
            db,
            session_ctx,
            buyer_id,
            updates=updates,
        )
    except DomainOperationError as exc:
        raise_http_from_domain_error(exc)
    return BuyerResponse.from_orm_buyer(buyer)
