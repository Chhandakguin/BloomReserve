"""Recovery proposal generation, inspection, farmer approval, and rejection endpoints (BR06, BR07, BR09, BR11)."""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.errors import raise_http_from_domain_error
from app.api.schemas import (
    ApproveRecoveryResponse,
    HarvestLotResponse,
    OrderResponse,
    ProposeRecoveryRequest,
    RecoveryProposalResponse,
)
from app.auth.dependencies import (
    assert_workspace_access,
    get_app_settings,
    require_farmer,
)
from app.auth.tokens import SessionContext
from app.config import Settings
from app.db.models import RecoveryProposal, TriggerReason
from app.db.session import get_db
from app.services.transactions import (
    DomainOperationError,
    approve_recovery_proposal,
    propose_recovery_for_lot,
    reject_recovery_proposal,
)

router = APIRouter(prefix="/api/recovery", tags=["recovery"])


@router.post(
    "/{lot_id}/propose",
    response_model=RecoveryProposalResponse,
    status_code=status.HTTP_201_CREATED,
)
def propose_recovery(
    lot_id: uuid.UUID,
    payload: ProposeRecoveryRequest | None = Body(default=None),
    session_ctx: SessionContext = Depends(require_farmer),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> RecoveryProposalResponse:
    req = payload or ProposeRecoveryRequest()
    try:
        proposal, opt = propose_recovery_for_lot(
            db,
            session_ctx,
            harvest_lot_id=lot_id,
            trigger_reason=TriggerReason(req.trigger_reason),
            include_external_contacts=req.include_external_contacts,
            proposal_ttl_seconds=settings.recovery_proposal_ttl_seconds,
        )
    except DomainOperationError as exc:
        raise_http_from_domain_error(exc)

    return RecoveryProposalResponse.from_orm_proposal(
        proposal, trace=opt.to_trace_dict()
    )


@router.get("/{proposal_id}", response_model=RecoveryProposalResponse)
def get_recovery_proposal(
    proposal_id: uuid.UUID,
    session_ctx: SessionContext = Depends(require_farmer),
    db: Session = Depends(get_db),
) -> RecoveryProposalResponse:
    proposal = db.get(RecoveryProposal, proposal_id)
    if proposal is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Recovery proposal not found",
        )
    assert_workspace_access(session_ctx, proposal.workspace_id)
    return RecoveryProposalResponse.from_orm_proposal(proposal)


@router.post("/{proposal_id}/approve", response_model=ApproveRecoveryResponse)
def approve_recovery(
    proposal_id: uuid.UUID,
    session_ctx: SessionContext = Depends(require_farmer),
    db: Session = Depends(get_db),
) -> ApproveRecoveryResponse:
    try:
        result = approve_recovery_proposal(
            db,
            session_ctx,
            proposal_id=proposal_id,
        )
    except DomainOperationError as exc:
        raise_http_from_domain_error(exc)

    return ApproveRecoveryResponse(
        proposal=RecoveryProposalResponse.from_orm_proposal(result.proposal),
        harvest_lot=HarvestLotResponse.from_orm_lot(result.harvest_lot),
        orders=[OrderResponse.from_orm_order(o) for o in result.orders],
        confirmed_revenue_inr=result.confirmed_revenue_inr,
        pending_external_offer_net_inr=result.pending_external_offer_net_inr,
    )


@router.post("/{proposal_id}/reject", response_model=RecoveryProposalResponse)
def reject_recovery(
    proposal_id: uuid.UUID,
    session_ctx: SessionContext = Depends(require_farmer),
    db: Session = Depends(get_db),
) -> RecoveryProposalResponse:
    try:
        proposal = reject_recovery_proposal(
            db,
            session_ctx,
            proposal_id=proposal_id,
        )
    except DomainOperationError as exc:
        raise_http_from_domain_error(exc)

    return RecoveryProposalResponse.from_orm_proposal(proposal)
