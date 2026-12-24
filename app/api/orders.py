"""Atomic buyer order placement and cancellation endpoints (BR05, BR06, BR11)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.errors import raise_http_from_domain_error
from app.api.schemas import (
    BuyerHarvestLotResponse,
    HarvestLotResponse,
    OrderCancelResponse,
    OrderCreateRequest,
    OrderResponse,
    RecoveryProposalResponse,
)
from app.auth.dependencies import (
    get_app_settings,
    get_current_session,
    require_buyer,
)
from app.auth.tokens import SessionContext, SessionRole
from app.config import Settings
from app.db.models import Buyer, BuyerType, Order
from app.db.session import get_db
from app.services.transactions import (
    DomainOperationError,
    cancel_order_and_propose_recovery,
    place_buyer_order,
)

router = APIRouter(prefix="/api/orders", tags=["orders"])


@router.post("", response_model=OrderResponse, status_code=status.HTTP_201_CREATED)
def create_order(
    payload: OrderCreateRequest,
    session_ctx: SessionContext = Depends(require_buyer),
    db: Session = Depends(get_db),
) -> OrderResponse:
    try:
        order, _lot, _buyer = place_buyer_order(
            db,
            session_ctx,
            harvest_lot_id=payload.harvest_lot_id,
            buyer_id=payload.buyer_id,
            quantity_kg=payload.quantity_kg,
            expected_lot_version=payload.expected_lot_version,
            expected_buyer_version=payload.expected_buyer_version,
        )
    except DomainOperationError as exc:
        raise_http_from_domain_error(exc)
    return OrderResponse.from_orm_order(order)


@router.get("", response_model=list[OrderResponse])
def list_orders(
    session_ctx: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db),
) -> list[OrderResponse]:
    stmt = select(Order).where(Order.workspace_id == session_ctx.workspace_id)
    if session_ctx.role == SessionRole.BUYER:
        stmt = stmt.join(
            Buyer,
            (Buyer.workspace_id == Order.workspace_id) & (Buyer.id == Order.buyer_id),
        ).where(Buyer.buyer_type == BuyerType.STANDING_PLATFORM.value)
    stmt = stmt.order_by(Order.created_at.desc())
    orders = db.scalars(stmt).all()
    return [OrderResponse.from_orm_order(o) for o in orders]


@router.post("/{order_id}/cancel", response_model=OrderCancelResponse)
def cancel_order(
    order_id: uuid.UUID,
    session_ctx: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> OrderCancelResponse:
    try:
        order, lot, proposal, opt = cancel_order_and_propose_recovery(
            db,
            session_ctx,
            order_id=order_id,
            proposal_ttl_seconds=settings.recovery_proposal_ttl_seconds,
        )
    except DomainOperationError as exc:
        raise_http_from_domain_error(exc)

    # Role isolation (BR11): buyers cancelling a platform order trigger autonomous recovery
    # for the farmer, but never receive the farmer's private recovery proposal, competitor
    # bids, external farmer contacts, or reserve/fallback pricing.
    visible_proposal = (
        RecoveryProposalResponse.from_orm_proposal(
            proposal, trace=opt.to_trace_dict() if opt is not None else None
        )
        if session_ctx.role == SessionRole.FARMER
        else None
    )

    visible_lot: HarvestLotResponse | BuyerHarvestLotResponse = (
        BuyerHarvestLotResponse.from_orm_lot(lot)
        if session_ctx.role == SessionRole.BUYER
        else HarvestLotResponse.from_orm_lot(lot)
    )

    return OrderCancelResponse(
        order=OrderResponse.from_orm_order(order),
        harvest_lot=visible_lot,
        recovery_proposal_id=proposal.id,
        recovery_proposal=visible_proposal,
    )
