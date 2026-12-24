"""Atomic harvest, buyer, order, cancellation, and farmer approval transactions (BR05, BR07, BR10, BR11).

All mutating operations execute inside `atomic_write_transaction(db)`:
- SQLite: `BEGIN IMMEDIATE` write lock + `PRAGMA busy_timeout`
- PostgreSQL: `SELECT ... FOR UPDATE` row locks acquired in strict global DAG order:
      RecoveryProposal -> Order -> HarvestLot -> Buyer (sorted by Buyer.id)
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from typing import Any
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.auth.tokens import SessionContext, SessionRole
from app.db.base import utcnow
from app.db.locks import atomic_write_transaction, for_update_query
from app.db.models import (
    Buyer,
    BuyerType,
    FlowerType,
    HarvestLot,
    Order,
    OrderStatus,
    RecoveryProposal,
    RecoveryProposalStatus,
    StorageCondition,
    TriggerReason,
    Workspace,
    WorkspaceMode,
)
from app.optimizer import (
    OptimizationResult,
    build_deterministic_explanations,
    build_solver_limit_explanations,
    build_status_aware_explanations_for_proposal,
    buyer_candidate_from_model,
    lot_input_from_model,
    optimize_split_lot,
)
from app.risk.assessor import FreshnessRiskAssessment
from app.vision.guard import VisionAssessment

_ZERO_KG = Decimal("0.000")
_ZERO_INR = Decimal("0.00")
_INR_QUANTUM = Decimal("0.01")


class DomainOperationError(Exception):
    """Base class for domain transaction errors."""


class NotFoundOperationError(DomainOperationError):
    """Raised when a target entity does not exist."""


class ForbiddenOperationError(DomainOperationError):
    """Raised when role or workspace authorization denies an operation."""


class ConflictOperationError(DomainOperationError):
    """Raised on version/capacity/inventory/expiry/status conflict (`409`)."""

    def __init__(
        self,
        message: str,
        *,
        reasons: list[str] | None = None,
        proposal_status: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.reasons = reasons or []
        self.proposal_status = proposal_status


class ValidationOperationError(DomainOperationError):
    """Raised on invalid domain input (`422`)."""


def _round_inr(val: Decimal) -> Decimal:
    return val.quantize(_INR_QUANTUM, rounding=ROUND_HALF_UP)


def _normalize_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _assert_workspace(session_ctx: SessionContext, target_workspace_id: uuid.UUID) -> None:
    if session_ctx.workspace_id != target_workspace_id:
        raise ForbiddenOperationError("Cross-workspace access is forbidden")


def _assert_role(session_ctx: SessionContext, required: SessionRole) -> None:
    if session_ctx.role != required:
        raise ForbiddenOperationError("Insufficient role permissions for this operation")


def _assert_lot_invariant(lot: HarvestLot) -> None:
    """Defense-in-depth Python check of exact inventory conservation before commit."""
    buckets = (
        lot.available_kg,
        lot.reserved_kg,
        lot.confirmed_sold_kg,
        lot.pending_external_offer_kg,
    )
    if any(b < _ZERO_KG for b in buckets) or lot.total_kg < _ZERO_KG:
        raise ConflictOperationError("Inventory bucket cannot be negative")
    if sum(buckets, _ZERO_KG) != lot.total_kg:
        raise ConflictOperationError("Inventory conservation invariant violated")


def _build_deterministic_explanation_en(opt: OptimizationResult) -> str:
    """Backward-compatible wrapper returning deterministic English Rupee explanation."""
    return build_deterministic_explanations(opt).explanation_en


def _compute_proposal_expiry(
    *,
    now: datetime,
    ttl_seconds: int,
    opt: OptimizationResult,
    buyers_by_id: dict[uuid.UUID, Buyer],
) -> datetime:
    """Cap proposal expiry by `now + ttl_seconds` and any selected buyer's expiry/deadline."""
    candidates = [now + timedelta(seconds=ttl_seconds)]
    for alloc in opt.allocations:
        b = buyers_by_id.get(alloc.buyer_id)
        if b is not None:
            candidates.append(_normalize_utc(b.expires_at))
            candidates.append(_normalize_utc(b.deadline_at))
    earliest = min(candidates)
    # Ensure expires_at is strictly after `now` only when feasible; if infeasible, `now + ttl`.
    if not opt.is_feasible:
        return now + timedelta(seconds=ttl_seconds)
    return earliest


def _cancelled_standing_buyer_ids_for_lot(
    db: Session, workspace_id: uuid.UUID, lot_id: uuid.UUID
) -> set[uuid.UUID]:
    """Return standing-platform buyer IDs that have already cancelled an order on `lot_id`."""
    stmt = (
        select(Order.buyer_id)
        .join(
            Buyer,
            (Buyer.workspace_id == Order.workspace_id) & (Buyer.id == Order.buyer_id),
        )
        .where(
            Order.workspace_id == workspace_id,
            Order.harvest_lot_id == lot_id,
            Order.status == OrderStatus.CANCELLED.value,
            Buyer.buyer_type == BuyerType.STANDING_PLATFORM.value,
        )
    )
    return set(db.scalars(stmt).all())


def _create_proposal_record(
    db: Session,
    *,
    lot: HarvestLot,
    buyers: list[Buyer],
    excluded_buyer_ids: set[uuid.UUID],
    trigger_reason: TriggerReason,
    now: datetime,
    proposal_ttl_seconds: int,
    include_external_contacts: bool = True,
    fallback_on_solver_limit: bool = False,
) -> tuple[RecoveryProposal, OptimizationResult | None]:
    active_candidates = [
        buyer_candidate_from_model(b)
        for b in buyers
        if b.id not in excluded_buyer_ids
    ]
    try:
        opt = optimize_split_lot(
            lot_input_from_model(lot),
            active_candidates,
            now=now,
            include_external_contacts=include_external_contacts,
        )
    except ValueError as exc:
        if not fallback_on_solver_limit:
            raise ValidationOperationError(str(exc)) from exc
        fb_net = _round_inr(lot.available_kg * lot.fallback_net_per_kg)
        limit_expl = build_solver_limit_explanations(
            unallocated_kg=lot.available_kg,
            fallback_net_inr=fb_net,
            detail=str(exc),
        )
        proposal = RecoveryProposal(
            workspace_id=lot.workspace_id,
            harvest_lot_id=lot.id,
            trigger_reason=trigger_reason.value,
            unallocated_kg=lot.available_kg,
            status=RecoveryProposalStatus.NO_FEASIBLE_RECOVERY.value,
            allocations_json=[],
            total_net_inr=fb_net,
            fallback_remaining_kg=lot.available_kg,
            fallback_net_inr=fb_net,
            explanation_en=limit_expl.explanation_en,
            explanation_bn=limit_expl.explanation_bn,
            explanation_hi=limit_expl.explanation_hi,
            expires_at=now + timedelta(seconds=proposal_ttl_seconds),
            created_at=now,
        )
        db.add(proposal)
        db.flush()
        return proposal, None

    buyers_by_id = {b.id: b for b in buyers}
    exp_at = _compute_proposal_expiry(
        now=now,
        ttl_seconds=proposal_ttl_seconds,
        opt=opt,
        buyers_by_id=buyers_by_id,
    )
    explanations = build_deterministic_explanations(opt)
    proposal = RecoveryProposal(
        workspace_id=lot.workspace_id,
        harvest_lot_id=lot.id,
        trigger_reason=trigger_reason.value,
        unallocated_kg=opt.unallocated_kg,
        status=opt.status.value,
        allocations_json=opt.to_allocations_json(),
        total_net_inr=opt.total_net_inr,
        fallback_remaining_kg=opt.fallback_remaining_kg,
        fallback_net_inr=opt.fallback_net_inr,
        explanation_en=explanations.explanation_en,
        explanation_bn=explanations.explanation_bn,
        explanation_hi=explanations.explanation_hi,
        expires_at=exp_at,
        created_at=now,
    )
    db.add(proposal)
    db.flush()
    return proposal, opt


def create_harvest_lot_idempotent(
    db: Session,
    session_ctx: SessionContext,
    *,
    client_request_id: uuid.UUID,
    flower_type: FlowerType,
    total_kg: Decimal,
    storage_condition: StorageCondition = StorageCondition.AMBIENT,
    harvested_at: datetime | None = None,
    district: str | None = None,
    lat: float | None = None,
    lng: float | None = None,
    min_acceptable_price_per_kg: Decimal = _ZERO_INR,
    fallback_net_per_kg: Decimal = _ZERO_INR,
) -> tuple[HarvestLot, bool]:
    """Create a `HarvestLot` atomically and idempotently by `client_request_id`."""
    _assert_role(session_ctx, SessionRole.FARMER)
    if total_kg <= _ZERO_KG:
        raise ValidationOperationError("total_kg must be strictly positive")
    if min_acceptable_price_per_kg < _ZERO_INR or fallback_net_per_kg < _ZERO_INR:
        raise ValidationOperationError("Prices must be non-negative")

    now = utcnow()
    eff_harvested_at = _normalize_utc(harvested_at) if harvested_at is not None else now

    def _validate_existing_lot(existing: HarvestLot) -> tuple[HarvestLot, bool]:
        if existing.workspace_id != session_ctx.workspace_id:
            raise ConflictOperationError(
                "client_request_id conflicts with an existing request"
            )
        harvested_at_mismatch = (
            harvested_at is not None
            and _normalize_utc(existing.harvested_at) != _normalize_utc(harvested_at)
        )
        if (
            existing.flower_type != flower_type.value
            or existing.total_kg != total_kg
            or existing.storage_condition != storage_condition.value
            or existing.min_acceptable_price_per_kg != min_acceptable_price_per_kg
            or existing.fallback_net_per_kg != fallback_net_per_kg
            or existing.district != district
            or existing.lat != lat
            or existing.lng != lng
            or harvested_at_mismatch
        ):
            raise ConflictOperationError(
                "client_request_id already exists with different harvest parameters"
            )
        return existing, False

    try:
        with atomic_write_transaction(db):
            stmt = for_update_query(
                select(HarvestLot).where(HarvestLot.client_request_id == client_request_id),
                db,
            )
            existing = db.scalars(stmt).first()
            if existing is not None:
                return _validate_existing_lot(existing)

            lot = HarvestLot(
                workspace_id=session_ctx.workspace_id,
                client_request_id=client_request_id,
                flower_type=flower_type.value,
                total_kg=total_kg,
                available_kg=total_kg,
                reserved_kg=_ZERO_KG,
                confirmed_sold_kg=_ZERO_KG,
                pending_external_offer_kg=_ZERO_KG,
                harvested_at=eff_harvested_at,
                storage_condition=storage_condition.value,
                district=district,
                lat=lat,
                lng=lng,
                min_acceptable_price_per_kg=min_acceptable_price_per_kg,
                fallback_net_per_kg=fallback_net_per_kg,
                version=1,
                created_at=now,
                updated_at=now,
            )
            _assert_lot_invariant(lot)
            db.add(lot)
            db.flush()
            return lot, True
    except IntegrityError:
        # Handles PostgreSQL READ COMMITTED concurrent INSERT race on new client_request_id.
        existing = db.scalars(
            select(HarvestLot).where(HarvestLot.client_request_id == client_request_id)
        ).first()
        if existing is not None:
            result = _validate_existing_lot(existing)
            db.commit()
            return result
        db.rollback()
        raise


def create_buyer_record(
    db: Session,
    session_ctx: SessionContext,
    *,
    name: str,
    buyer_type: BuyerType,
    flower_type: FlowerType,
    price_per_kg: Decimal,
    variable_cost_per_kg: Decimal,
    fixed_trip_cost: Decimal,
    max_capacity_kg: Decimal,
    remaining_capacity_kg: Decimal | None,
    deadline_at: datetime,
    expires_at: datetime,
    auto_match_authorized: bool,
    phone: str | None = None,
    distance_km: float | None = None,
    is_active: bool = True,
    now: datetime | None = None,
) -> Buyer:
    """Create a workspace-scoped buyer enforcing role boundaries."""
    if buyer_type == BuyerType.STANDING_PLATFORM:
        _assert_role(session_ctx, SessionRole.BUYER)
        is_synthetic = session_ctx.mode == WorkspaceMode.DEMO_ISOLATED
    else:
        _assert_role(session_ctx, SessionRole.FARMER)
        if auto_match_authorized:
            raise ValidationOperationError(
                "External farmer contacts can never enable auto_match_authorized"
            )
        is_synthetic = False

    eff_now = utcnow() if now is None else _normalize_utc(now)
    eff_rem = max_capacity_kg if remaining_capacity_kg is None else remaining_capacity_kg
    if max_capacity_kg <= _ZERO_KG:
        raise ValidationOperationError("max_capacity_kg must be strictly positive")
    if eff_rem < _ZERO_KG or eff_rem > max_capacity_kg:
        raise ValidationOperationError(
            "remaining_capacity_kg must satisfy 0 <= remaining_capacity_kg <= max_capacity_kg"
        )

    norm_exp = _normalize_utc(expires_at)
    norm_ddl = _normalize_utc(deadline_at)
    if norm_exp <= eff_now:
        raise ValidationOperationError("expires_at must be in the future")
    if norm_ddl <= eff_now:
        raise ValidationOperationError("deadline_at must be in the future")

    with atomic_write_transaction(db):
        buyer = Buyer(
            workspace_id=session_ctx.workspace_id,
            name=name,
            buyer_type=buyer_type.value,
            is_synthetic_demo=is_synthetic,
            phone=phone,
            flower_type=flower_type.value,
            price_per_kg=price_per_kg,
            variable_cost_per_kg=variable_cost_per_kg,
            fixed_trip_cost=fixed_trip_cost,
            distance_km=distance_km,
            max_capacity_kg=max_capacity_kg,
            remaining_capacity_kg=eff_rem,
            deadline_at=norm_ddl,
            expires_at=norm_exp,
            auto_match_authorized=auto_match_authorized,
            is_active=is_active,
            version=1,
            created_at=eff_now,
            updated_at=eff_now,
        )
        db.add(buyer)
        db.flush()
        return buyer


_NON_NULLABLE_BUYER_UPDATE_FIELDS = frozenset(
    {
        "price_per_kg",
        "variable_cost_per_kg",
        "fixed_trip_cost",
        "remaining_capacity_kg",
        "deadline_at",
        "expires_at",
        "auto_match_authorized",
        "is_active",
    }
)


def update_buyer_record(
    db: Session,
    session_ctx: SessionContext,
    buyer_id: uuid.UUID,
    *,
    updates: dict[str, Any],
    now: datetime | None = None,
) -> Buyer:
    """Atomically update a buyer record under lock and increment `buyer.version`."""
    for field_name, val in updates.items():
        if field_name in _NON_NULLABLE_BUYER_UPDATE_FIELDS and val is None:
            raise ValidationOperationError(f"Field '{field_name}' cannot be null")

    with atomic_write_transaction(db):
        stmt = for_update_query(select(Buyer).where(Buyer.id == buyer_id), db)
        buyer = db.scalars(stmt).first()
        if buyer is None:
            raise NotFoundOperationError("Buyer not found")
        _assert_workspace(session_ctx, buyer.workspace_id)

        if buyer.buyer_type == BuyerType.STANDING_PLATFORM.value:
            _assert_role(session_ctx, SessionRole.BUYER)
        else:
            _assert_role(session_ctx, SessionRole.FARMER)
            if updates.get("auto_match_authorized") is True:
                raise ValidationOperationError(
                    "External farmer contacts can never enable auto_match_authorized"
                )

        if not updates:
            return buyer

        eff_now = utcnow() if now is None else _normalize_utc(now)

        for field_name, val in updates.items():
            if field_name in {"expires_at", "deadline_at"} and val is not None:
                val = _normalize_utc(val)
            setattr(buyer, field_name, val)

        if buyer.remaining_capacity_kg < _ZERO_KG or (
            buyer.remaining_capacity_kg > buyer.max_capacity_kg
        ):
            raise ValidationOperationError(
                "remaining_capacity_kg must satisfy 0 <= remaining_capacity_kg <= max_capacity_kg"
            )

        buyer.version += 1
        buyer.updated_at = eff_now
        db.flush()
        return buyer


def place_buyer_order(
    db: Session,
    session_ctx: SessionContext,
    *,
    harvest_lot_id: uuid.UUID,
    buyer_id: uuid.UUID,
    quantity_kg: Decimal,
    expected_lot_version: int | None = None,
    expected_buyer_version: int | None = None,
    now: datetime | None = None,
    before_commit_hook: Callable[[], None] | None = None,
) -> tuple[Order, HarvestLot, Buyer]:
    """Place an atomic standing-platform buyer order under database write locks (BR05, BR11)."""
    _assert_role(session_ctx, SessionRole.BUYER)
    if quantity_kg <= _ZERO_KG:
        raise ValidationOperationError("quantity_kg must be strictly positive")

    with atomic_write_transaction(db):
        # Global lock order: HarvestLot -> Buyer
        lot = db.scalars(
            for_update_query(select(HarvestLot).where(HarvestLot.id == harvest_lot_id), db)
        ).first()
        if lot is None:
            raise NotFoundOperationError("Harvest lot not found")
        _assert_workspace(session_ctx, lot.workspace_id)

        buyer = db.scalars(
            for_update_query(select(Buyer).where(Buyer.id == buyer_id), db)
        ).first()
        if buyer is None:
            raise NotFoundOperationError("Buyer not found")
        _assert_workspace(session_ctx, buyer.workspace_id)

        # Sample validation timestamp strictly AFTER acquiring all required row locks.
        eff_now = utcnow() if now is None else _normalize_utc(now)

        if buyer.buyer_type != BuyerType.STANDING_PLATFORM.value:
            raise ForbiddenOperationError(
                "Only standing_platform buyers may place portal orders"
            )
        if not buyer.is_active:
            raise ConflictOperationError("Buyer demand is inactive", reasons=["buyer_inactive"])
        if buyer.flower_type != lot.flower_type:
            raise ConflictOperationError(
                "Buyer flower_type does not match harvest lot",
                reasons=["flower_type_mismatch"],
            )
        if _normalize_utc(buyer.expires_at) <= eff_now:
            raise ConflictOperationError(
                "Buyer standing demand has expired", reasons=["buyer_demand_expired"]
            )
        if _normalize_utc(buyer.deadline_at) <= eff_now:
            raise ConflictOperationError(
                "Buyer delivery deadline has passed", reasons=["buyer_deadline_passed"]
            )
        if expected_lot_version is not None and lot.version != expected_lot_version:
            raise ConflictOperationError(
                "Harvest lot version mismatch", reasons=["lot_version_mismatch"]
            )
        if expected_buyer_version is not None and buyer.version != expected_buyer_version:
            raise ConflictOperationError(
                "Buyer version mismatch", reasons=["buyer_version_mismatch"]
            )
        if buyer.price_per_kg < lot.min_acceptable_price_per_kg:
            raise ConflictOperationError(
                "Order unit price is below farmer minimum acceptable price",
                reasons=["below_min_acceptable_price"],
            )
        if lot.available_kg < quantity_kg:
            raise ConflictOperationError(
                "Insufficient available inventory on harvest lot",
                reasons=["insufficient_available_inventory"],
            )
        if buyer.remaining_capacity_kg < quantity_kg:
            raise ConflictOperationError(
                "Insufficient remaining capacity on buyer demand",
                reasons=["insufficient_buyer_capacity"],
            )

        exact_net = (
            quantity_kg * (buyer.price_per_kg - buyer.variable_cost_per_kg)
            - buyer.fixed_trip_cost
        )
        settled_net = _round_inr(exact_net)
        exact_fb = quantity_kg * lot.fallback_net_per_kg
        settled_fb = max(_round_inr(exact_fb), _ZERO_INR)
        if exact_net <= exact_fb or settled_net <= settled_fb:
            raise ConflictOperationError(
                "Order does not beat farmer fallback net value",
                reasons=["order_not_profitable_over_fallback"],
            )

        lot.available_kg -= quantity_kg
        lot.confirmed_sold_kg += quantity_kg
        lot.version += 1
        lot.updated_at = eff_now
        _assert_lot_invariant(lot)

        buyer.remaining_capacity_kg -= quantity_kg
        buyer.version += 1
        buyer.updated_at = eff_now

        order = Order(
            workspace_id=lot.workspace_id,
            harvest_lot_id=lot.id,
            buyer_id=buyer.id,
            quantity_kg=quantity_kg,
            unit_price=buyer.price_per_kg,
            fixed_trip_cost=buyer.fixed_trip_cost,
            variable_cost_per_kg=buyer.variable_cost_per_kg,
            expected_net_inr=settled_net,
            status=OrderStatus.PLATFORM_VERIFIED_CONFIRMED.value,
            expires_at=_normalize_utc(buyer.expires_at),
            created_at=eff_now,
            updated_at=eff_now,
        )
        db.add(order)
        db.flush()

        if before_commit_hook is not None:
            before_commit_hook()

        return order, lot, buyer


def cancel_order_and_propose_recovery(
    db: Session,
    session_ctx: SessionContext,
    *,
    order_id: uuid.UUID,
    proposal_ttl_seconds: int = 900,
    now: datetime | None = None,
    before_commit_hook: Callable[[], None] | None = None,
) -> tuple[Order, HarvestLot, RecoveryProposal, OptimizationResult | None]:
    """Atomically cancel an order, restore inventory, and generate a recovery proposal (BR05, BR06, BR11)."""
    with atomic_write_transaction(db):
        # Global lock order: Order -> HarvestLot -> Buyer (sorted by Buyer.id)
        order = db.scalars(
            for_update_query(select(Order).where(Order.id == order_id), db)
        ).first()
        if order is None:
            raise NotFoundOperationError("Order not found")
        _assert_workspace(session_ctx, order.workspace_id)

        lot = db.scalars(
            for_update_query(
                select(HarvestLot).where(HarvestLot.id == order.harvest_lot_id), db
            )
        ).first()
        if lot is None:
            raise NotFoundOperationError("Harvest lot not found")

        workspace_buyers = list(
            db.scalars(
                for_update_query(
                    select(Buyer)
                    .where(Buyer.workspace_id == order.workspace_id)
                    .order_by(Buyer.id),
                    db,
                )
            ).all()
        )
        # Sample timestamp strictly AFTER acquiring all required row locks.
        eff_now = utcnow() if now is None else _normalize_utc(now)
        buyers_by_id = {b.id: b for b in workspace_buyers}
        order_buyer = buyers_by_id.get(order.buyer_id)
        if order_buyer is None:
            raise NotFoundOperationError("Order buyer not found")

        # Role authorization is checked unconditionally by buyer_type before status check
        if order_buyer.buyer_type == BuyerType.STANDING_PLATFORM.value:
            _assert_role(session_ctx, SessionRole.BUYER)
        else:
            _assert_role(session_ctx, SessionRole.FARMER)

        if order.status not in {
            OrderStatus.PLATFORM_VERIFIED_CONFIRMED.value,
            OrderStatus.OFFER_PENDING_REPLY.value,
        }:
            raise ConflictOperationError(
                f"Order cannot be cancelled from status '{order.status}'",
                reasons=[f"order_already_{order.status}"],
            )

        if order.status == OrderStatus.PLATFORM_VERIFIED_CONFIRMED.value:
            if lot.confirmed_sold_kg < order.quantity_kg:
                raise ConflictOperationError("Inconsistent confirmed_sold_kg on lot")
            lot.confirmed_sold_kg -= order.quantity_kg
            lot.available_kg += order.quantity_kg
        else:
            if lot.pending_external_offer_kg < order.quantity_kg:
                raise ConflictOperationError(
                    "Inconsistent pending_external_offer_kg on lot"
                )
            lot.pending_external_offer_kg -= order.quantity_kg
            lot.available_kg += order.quantity_kg

        lot.version += 1
        lot.updated_at = eff_now
        _assert_lot_invariant(lot)

        restored_cap = order_buyer.remaining_capacity_kg + order.quantity_kg
        order_buyer.remaining_capacity_kg = (
            restored_cap
            if restored_cap <= order_buyer.max_capacity_kg
            else order_buyer.max_capacity_kg
        )
        order_buyer.version += 1
        order_buyer.updated_at = eff_now

        order.status = OrderStatus.CANCELLED.value
        order.updated_at = eff_now
        db.flush()

        # Exclude any standing buyer that cancelled on this lot + the just-cancelled buyer
        excluded_ids = _cancelled_standing_buyer_ids_for_lot(db, lot.workspace_id, lot.id)
        excluded_ids.add(order.buyer_id)

        proposal, opt = _create_proposal_record(
            db,
            lot=lot,
            buyers=workspace_buyers,
            excluded_buyer_ids=excluded_ids,
            trigger_reason=TriggerReason.ORDER_CANCELLED,
            now=eff_now,
            proposal_ttl_seconds=proposal_ttl_seconds,
            fallback_on_solver_limit=True,
        )

        if before_commit_hook is not None:
            before_commit_hook()

        return order, lot, proposal, opt


def propose_recovery_for_lot(
    db: Session,
    session_ctx: SessionContext,
    *,
    harvest_lot_id: uuid.UUID,
    trigger_reason: TriggerReason = TriggerReason.MANUAL_RECHECK,
    include_external_contacts: bool = True,
    proposal_ttl_seconds: int = 900,
    now: datetime | None = None,
) -> tuple[RecoveryProposal, OptimizationResult]:
    """Generate and persist a recovery proposal for a harvest lot under lock (BR06, BR09)."""
    _assert_role(session_ctx, SessionRole.FARMER)

    with atomic_write_transaction(db):
        lot = db.scalars(
            for_update_query(
                select(HarvestLot).where(HarvestLot.id == harvest_lot_id), db
            )
        ).first()
        if lot is None:
            raise NotFoundOperationError("Harvest lot not found")
        _assert_workspace(session_ctx, lot.workspace_id)

        workspace_buyers = list(
            db.scalars(
                for_update_query(
                    select(Buyer)
                    .where(Buyer.workspace_id == lot.workspace_id)
                    .order_by(Buyer.id),
                    db,
                )
            ).all()
        )
        eff_now = utcnow() if now is None else _normalize_utc(now)
        excluded_ids = _cancelled_standing_buyer_ids_for_lot(db, lot.workspace_id, lot.id)

        proposal, opt = _create_proposal_record(
            db,
            lot=lot,
            buyers=workspace_buyers,
            excluded_buyer_ids=excluded_ids,
            trigger_reason=trigger_reason,
            now=eff_now,
            proposal_ttl_seconds=proposal_ttl_seconds,
            include_external_contacts=include_external_contacts,
        )
        assert opt is not None
        return proposal, opt


def reject_recovery_proposal(
    db: Session,
    session_ctx: SessionContext,
    *,
    proposal_id: uuid.UUID,
) -> RecoveryProposal:
    """Allow farmer to explicitly reject an `awaiting_farmer_approval` proposal."""
    _assert_role(session_ctx, SessionRole.FARMER)

    with atomic_write_transaction(db):
        proposal = db.scalars(
            for_update_query(
                select(RecoveryProposal).where(RecoveryProposal.id == proposal_id), db
            )
        ).first()
        if proposal is None:
            raise NotFoundOperationError("Recovery proposal not found")
        _assert_workspace(session_ctx, proposal.workspace_id)

        if proposal.status != RecoveryProposalStatus.AWAITING_FARMER_APPROVAL.value:
            raise ConflictOperationError(
                f"Proposal cannot be rejected from status '{proposal.status}'",
                proposal_status=proposal.status,
                reasons=[f"proposal_status_{proposal.status}"],
            )

        proposal.status = RecoveryProposalStatus.REJECTED_BY_FARMER.value
        rej_expl = build_status_aware_explanations_for_proposal(proposal)
        proposal.explanation_en = rej_expl.explanation_en
        proposal.explanation_bn = rej_expl.explanation_bn
        proposal.explanation_hi = rej_expl.explanation_hi
        db.flush()
        return proposal


@dataclass(frozen=True, slots=True)
class ApprovalExecutionResult:
    """Result of atomically revalidating and executing a farmer-approved recovery proposal."""

    proposal: RecoveryProposal
    harvest_lot: HarvestLot
    orders: tuple[Order, ...]
    confirmed_revenue_inr: Decimal
    pending_external_offer_net_inr: Decimal


def approve_recovery_proposal(
    db: Session,
    session_ctx: SessionContext,
    *,
    proposal_id: uuid.UUID,
    now: datetime | None = None,
    before_commit_hook: Callable[[], None] | None = None,
) -> ApprovalExecutionResult:
    """Atomically revalidate versions, prices, costs, expiry, capacity, inventory & auth (BR07, BR11).

    - Duplicate approvals or non-awaiting proposals raise `ConflictOperationError` (`409`)
      without overwriting historical proposal status.
    - Stale awaiting proposals are marked `stale_rejected`, committed cleanly with zero
      inventory/capacity/order writes, and raise `ConflictOperationError` (`409`).
    - Valid proposals atomically update `HarvestLot` (`confirmed_sold_kg` for standing
      platform demand, `pending_external_offer_kg` for external farmer contacts), update
      `Buyer.remaining_capacity_kg` and versions, create `Order` rows (`platform_verified_confirmed`
      vs `offer_pending_reply`), and mark `proposal.status = 'approved_executed'`.
    """
    _assert_role(session_ctx, SessionRole.FARMER)

    stale_reasons: list[str] = []

    with atomic_write_transaction(db):
        # Global lock order: RecoveryProposal -> HarvestLot -> Buyer (sorted by Buyer.id)
        proposal = db.scalars(
            for_update_query(
                select(RecoveryProposal).where(RecoveryProposal.id == proposal_id), db
            )
        ).first()
        if proposal is None:
            raise NotFoundOperationError("Recovery proposal not found")
        _assert_workspace(session_ctx, proposal.workspace_id)

        if proposal.status != RecoveryProposalStatus.AWAITING_FARMER_APPROVAL.value:
            raise ConflictOperationError(
                f"Proposal cannot be approved from status '{proposal.status}'",
                proposal_status=proposal.status,
                reasons=[f"proposal_status_{proposal.status}"],
            )

        lot = db.scalars(
            for_update_query(
                select(HarvestLot).where(HarvestLot.id == proposal.harvest_lot_id), db
            )
        ).first()
        if lot is None or lot.workspace_id != proposal.workspace_id:
            stale_reasons.append("harvest_lot_missing")

        allocations = proposal.allocations_json or []
        if not allocations:
            stale_reasons.append("empty_allocations")

        parsed_items: list[
            tuple[uuid.UUID, str, Decimal, Decimal, Decimal, Decimal, Decimal, int, int]
        ] = []
        target_buyer_ids: list[uuid.UUID] = []
        seen_buyer_ids: set[uuid.UUID] = set()

        for raw in allocations:
            try:
                b_id = uuid.UUID(str(raw["buyer_id"]))
                b_type = str(raw["buyer_type"])
                q_i = Decimal(str(raw["q_i"]))
                p_i = Decimal(str(raw["p_i"]))
                c_i = Decimal(str(raw["c_i"]))
                f_i = Decimal(str(raw["F_i"]))
                net_i = Decimal(str(raw["net_inr"]))
                b_ver = int(raw["buyer_version_snapshot"])
                l_ver = int(raw["lot_version_snapshot"])
            except Exception:
                stale_reasons.append("malformed_allocation_snapshot")
                continue

            if b_id in seen_buyer_ids:
                stale_reasons.append("duplicate_buyer_in_proposal")
                continue
            seen_buyer_ids.add(b_id)
            target_buyer_ids.append(b_id)
            parsed_items.append((b_id, b_type, q_i, p_i, c_i, f_i, net_i, b_ver, l_ver))

        buyers_by_id: dict[uuid.UUID, Buyer] = {}
        if target_buyer_ids:
            locked_buyers = list(
                db.scalars(
                    for_update_query(
                        select(Buyer)
                        .where(
                            Buyer.workspace_id == proposal.workspace_id,
                            Buyer.id.in_(sorted(target_buyer_ids)),
                        )
                        .order_by(Buyer.id),
                        db,
                    )
                ).all()
            )
            buyers_by_id = {b.id: b for b in locked_buyers}

        # Sample validation timestamp strictly AFTER acquiring all required row locks.
        eff_now = utcnow() if now is None else _normalize_utc(now)

        if _normalize_utc(proposal.expires_at) <= eff_now:
            stale_reasons.append("proposal_expired")

        cancelled_standing_ids = (
            _cancelled_standing_buyer_ids_for_lot(db, proposal.workspace_id, lot.id)
            if lot is not None
            else set()
        )

        total_standing_q = _ZERO_KG
        total_external_q = _ZERO_KG

        if lot is not None:
            for (
                b_id,
                b_type,
                q_i,
                snap_p,
                snap_c,
                snap_f,
                snap_net,
                snap_b_ver,
                snap_l_ver,
            ) in parsed_items:
                if q_i <= _ZERO_KG:
                    stale_reasons.append(f"non_positive_quantity:{b_id}")
                    continue
                if lot.version != snap_l_ver:
                    stale_reasons.append("lot_version_mismatch")

                buyer = buyers_by_id.get(b_id)
                if buyer is None:
                    stale_reasons.append(f"buyer_missing:{b_id}")
                    continue
                if buyer.buyer_type != b_type:
                    stale_reasons.append(f"buyer_type_mismatch:{b_id}")
                if buyer.flower_type != lot.flower_type:
                    stale_reasons.append(f"flower_type_mismatch:{b_id}")
                if buyer.version != snap_b_ver:
                    stale_reasons.append(f"buyer_version_mismatch:{b_id}")
                if not buyer.is_active:
                    stale_reasons.append(f"buyer_inactive:{b_id}")
                if _normalize_utc(buyer.expires_at) <= eff_now:
                    stale_reasons.append(f"buyer_demand_expired:{b_id}")
                if _normalize_utc(buyer.deadline_at) <= eff_now:
                    stale_reasons.append(f"buyer_deadline_passed:{b_id}")
                if buyer.remaining_capacity_kg < q_i:
                    stale_reasons.append(f"insufficient_buyer_capacity:{b_id}")
                if buyer.price_per_kg < lot.min_acceptable_price_per_kg:
                    stale_reasons.append(f"below_min_acceptable_price:{b_id}")
                if buyer.price_per_kg != snap_p:
                    stale_reasons.append(f"buyer_price_changed:{b_id}")
                if buyer.variable_cost_per_kg != snap_c:
                    stale_reasons.append(f"buyer_variable_cost_changed:{b_id}")
                if buyer.fixed_trip_cost != snap_f:
                    stale_reasons.append(f"buyer_fixed_trip_cost_changed:{b_id}")

                if buyer.buyer_type == BuyerType.STANDING_PLATFORM.value:
                    if not buyer.auto_match_authorized:
                        stale_reasons.append(f"standing_demand_not_authorized:{b_id}")
                    if b_id in cancelled_standing_ids:
                        stale_reasons.append(f"buyer_cancelled_on_lot:{b_id}")
                    total_standing_q += q_i
                elif buyer.buyer_type == BuyerType.EXTERNAL_FARMER_CONTACT.value:
                    if buyer.auto_match_authorized:
                        stale_reasons.append(f"external_auto_match_invalid:{b_id}")
                    total_external_q += q_i
                else:
                    stale_reasons.append(f"invalid_buyer_type:{b_id}")

                exact_net = (
                    q_i * (buyer.price_per_kg - buyer.variable_cost_per_kg)
                    - buyer.fixed_trip_cost
                )
                settled_net = _round_inr(exact_net)
                exact_fb = q_i * lot.fallback_net_per_kg
                settled_fb = _round_inr(exact_fb)
                if (
                    settled_net != snap_net
                    or exact_net <= exact_fb
                    or settled_net <= settled_fb
                ):
                    stale_reasons.append(f"net_calculation_stale:{b_id}")

            total_q = total_standing_q + total_external_q
            if lot.available_kg < total_q:
                stale_reasons.append("insufficient_available_inventory")

        if stale_reasons:
            # Persist `stale_rejected` cleanly and commit zero inventory/capacity/order changes.
            deduped_reasons = list(dict.fromkeys(stale_reasons))
            proposal.status = RecoveryProposalStatus.STALE_REJECTED.value
            stale_expl = build_status_aware_explanations_for_proposal(
                proposal,
                now=eff_now,
                stale_reasons=deduped_reasons,
            )
            proposal.explanation_en = stale_expl.explanation_en
            proposal.explanation_bn = stale_expl.explanation_bn
            proposal.explanation_hi = stale_expl.explanation_hi
            db.flush()
        else:
            assert lot is not None
            total_q = total_standing_q + total_external_q
            lot.available_kg -= total_q
            lot.confirmed_sold_kg += total_standing_q
            lot.pending_external_offer_kg += total_external_q
            lot.version += 1
            lot.updated_at = eff_now
            _assert_lot_invariant(lot)

            created_orders: list[Order] = []
            confirmed_rev = _ZERO_INR
            pending_ext_rev = _ZERO_INR

            for (
                b_id,
                _b_type,
                q_i,
                _snap_p,
                _snap_c,
                _snap_f,
                snap_net,
                _snap_b_ver,
                _snap_l_ver,
            ) in parsed_items:
                buyer = buyers_by_id[b_id]
                buyer.remaining_capacity_kg -= q_i
                buyer.version += 1
                buyer.updated_at = eff_now

                if buyer.buyer_type == BuyerType.STANDING_PLATFORM.value:
                    ord_status = OrderStatus.PLATFORM_VERIFIED_CONFIRMED.value
                    confirmed_rev += snap_net
                else:
                    ord_status = OrderStatus.OFFER_PENDING_REPLY.value
                    pending_ext_rev += snap_net

                ord_row = Order(
                    workspace_id=proposal.workspace_id,
                    harvest_lot_id=lot.id,
                    buyer_id=buyer.id,
                    quantity_kg=q_i,
                    unit_price=buyer.price_per_kg,
                    fixed_trip_cost=buyer.fixed_trip_cost,
                    variable_cost_per_kg=buyer.variable_cost_per_kg,
                    expected_net_inr=snap_net,
                    status=ord_status,
                    expires_at=_normalize_utc(buyer.expires_at),
                    created_at=eff_now,
                    updated_at=eff_now,
                )
                db.add(ord_row)
                created_orders.append(ord_row)

            proposal.status = RecoveryProposalStatus.APPROVED_EXECUTED.value
            app_expl = build_status_aware_explanations_for_proposal(
                proposal, now=eff_now
            )
            proposal.explanation_en = app_expl.explanation_en
            proposal.explanation_bn = app_expl.explanation_bn
            proposal.explanation_hi = app_expl.explanation_hi
            db.flush()

            if before_commit_hook is not None:
                before_commit_hook()

    if stale_reasons:
        raise ConflictOperationError(
            "Recovery proposal is stale and was rejected",
            proposal_status=RecoveryProposalStatus.STALE_REJECTED.value,
            reasons=deduped_reasons,
        )

    return ApprovalExecutionResult(
        proposal=proposal,
        harvest_lot=lot,  # type: ignore[arg-type]
        orders=tuple(created_orders),
        confirmed_revenue_inr=confirmed_rev,
        pending_external_offer_net_inr=pending_ext_rev,
    )


@dataclass(frozen=True)
class InspectionPreflightSnapshot:
    """Lock-free snapshot of immutable/versioned HarvestLot inputs before external I/O."""

    flower_type: FlowerType
    storage_condition: StorageCondition
    district: str | None
    lat: float | None
    lng: float | None
    version: int


def preflight_harvest_lot_inspection(
    db: Session,
    session_ctx: SessionContext,
    *,
    harvest_lot_id: uuid.UUID,
    expected_lot_version: int | None = None,
) -> InspectionPreflightSnapshot:
    """Authorize farmer inspection and snapshot lot fields before external I/O.

    Ends the read-only transaction (`db.rollback()`) before returning so no database lock
    or connection is held across external Vision or Weather API requests.
    """
    _assert_role(session_ctx, SessionRole.FARMER)
    lot = db.get(HarvestLot, harvest_lot_id)
    if lot is None:
        db.rollback()
        raise NotFoundOperationError("Harvest lot not found")

    lot_workspace_id = lot.workspace_id
    snapshot = InspectionPreflightSnapshot(
        flower_type=FlowerType(lot.flower_type),
        storage_condition=StorageCondition(lot.storage_condition),
        district=lot.district,
        lat=lot.lat,
        lng=lot.lng,
        version=int(lot.version),
    )
    # Release implicit read transaction/connection immediately before any network call.
    db.rollback()

    _assert_workspace(session_ctx, lot_workspace_id)
    if expected_lot_version is not None and snapshot.version != expected_lot_version:
        raise ConflictOperationError(
            "Harvest lot version mismatch",
            reasons=["lot_version_mismatch"],
        )
    return snapshot


def persist_harvest_lot_vision_inspection(
    db: Session,
    session_ctx: SessionContext,
    *,
    harvest_lot_id: uuid.UUID,
    baseline_lot_version: int,
    expected_lot_version: int | None = None,
    assessment: VisionAssessment,
    risk_assessment: FreshnessRiskAssessment | None = None,
    before_commit_hook: Callable[[], None] | None = None,
) -> HarvestLot:
    """Revalidate workspace, role, and lot version under write lock and persist BR02/BR03 fields."""
    _assert_role(session_ctx, SessionRole.FARMER)

    with atomic_write_transaction(db):
        workspace = db.get(Workspace, session_ctx.workspace_id)
        if workspace is None or workspace.mode != session_ctx.mode.value:
            raise ForbiddenOperationError("Session workspace is invalid or no longer exists")

        locked_lot = db.scalars(
            for_update_query(
                select(HarvestLot).where(HarvestLot.id == harvest_lot_id),
                db,
            )
        ).first()
        if locked_lot is None:
            raise NotFoundOperationError("Harvest lot not found")
        _assert_workspace(session_ctx, locked_lot.workspace_id)

        if (
            expected_lot_version is not None
            and locked_lot.version != expected_lot_version
        ):
            raise ConflictOperationError(
                "Harvest lot version mismatch",
                reasons=["lot_version_mismatch"],
            )
        if locked_lot.version != baseline_lot_version:
            raise ConflictOperationError(
                "Harvest lot was modified concurrently during inspection",
                reasons=["lot_version_mismatch"],
            )

        eff_now = utcnow()
        locked_lot.vision_gate1_is_flower = assessment.vision_gate1_is_flower
        locked_lot.vision_gate2_clarity = assessment.vision_gate2_clarity.value
        locked_lot.observed_condition = assessment.observed_condition.value
        locked_lot.visual_notes_en = assessment.visual_notes_en
        locked_lot.visual_notes_bn = assessment.visual_notes_bn
        if risk_assessment is not None:
            locked_lot.weather_temp_c = risk_assessment.weather_temp_c
            locked_lot.weather_humidity_pct = risk_assessment.weather_humidity_pct
            locked_lot.weather_rain_mm = risk_assessment.weather_rain_mm
            locked_lot.freshness_risk = risk_assessment.freshness_risk.value
            locked_lot.risk_assumptions_json = risk_assessment.risk_assumptions_json
        locked_lot.version += 1
        locked_lot.updated_at = eff_now

        _assert_lot_invariant(locked_lot)
        db.flush()

        if before_commit_hook is not None:
            before_commit_hook()

        return locked_lot
