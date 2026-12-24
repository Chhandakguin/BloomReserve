"""Locked database schema for BloomReserve (SQLite and PostgreSQL compatible).

Implements the 5 core tables defined in TECHNICAL_SPEC.md Section 2:
- workspaces
- harvest_lots
- buyers
- orders
- recovery_proposals

All inventory invariants, capacity bounds, composite workspace-scoped foreign keys,
decimal scale enforcement, and enum value checks are enforced directly in the schema.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, QuantizedDecimal, utcnow


class WorkspaceMode(StrEnum):
    DEMO_ISOLATED = "demo_isolated"
    FARMER_LIVE = "farmer_live"


class FlowerType(StrEnum):
    MARIGOLD = "marigold"
    ROSE = "rose"
    TUBEROSE = "tuberose"
    JASMINE = "jasmine"
    OTHER = "other"


class StorageCondition(StrEnum):
    AMBIENT = "ambient"
    SHADED = "shaded"
    REFRIGERATED = "refrigerated"


class VisionClarity(StrEnum):
    SUFFICIENT = "sufficient"
    INSUFFICIENT = "insufficient"


class ObservedCondition(StrEnum):
    FRESH = "fresh"
    VISIBLY_WILTED = "visibly_wilted"
    MIXED_QUALITY = "mixed_quality"
    DAMAGED = "damaged"
    UNCERTAIN = "uncertain"
    REJECTED = "rejected"


class FreshnessRisk(StrEnum):
    LOWER_RISK = "lower_risk"
    ELEVATED_RISK = "elevated_risk"
    UNCERTAIN = "uncertain"


class BuyerType(StrEnum):
    STANDING_PLATFORM = "standing_platform"
    EXTERNAL_FARMER_CONTACT = "external_farmer_contact"


class OrderStatus(StrEnum):
    PLATFORM_VERIFIED_CONFIRMED = "platform_verified_confirmed"
    OFFER_PENDING_REPLY = "offer_pending_reply"
    FARMER_REPORTED_EXTERNAL_ACCEPTED = "farmer_reported_external_accepted"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class TriggerReason(StrEnum):
    ORDER_CANCELLED = "order_cancelled"
    SURPLUS_RISK = "surplus_risk"
    MANUAL_RECHECK = "manual_recheck"


class RecoveryProposalStatus(StrEnum):
    AWAITING_FARMER_APPROVAL = "awaiting_farmer_approval"
    APPROVED_EXECUTED = "approved_executed"
    REJECTED_BY_FARMER = "rejected_by_farmer"
    STALE_REJECTED = "stale_rejected"
    NO_FEASIBLE_RECOVERY = "no_feasible_recovery"


class Workspace(Base):
    """Isolated demo or live farmer workspace."""

    __tablename__ = "workspaces"
    __table_args__ = (
        CheckConstraint(
            "mode IN ('demo_isolated', 'farmer_live')",
            name="workspace_mode_valid",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    mode: Mapped[str] = mapped_column(
        String(32), nullable=False, default=WorkspaceMode.DEMO_ISOLATED.value
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    harvest_lots: Mapped[list[HarvestLot]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )
    buyers: Mapped[list[Buyer]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )
    # Order history is preserved via ON DELETE RESTRICT on Order foreign keys;
    # do not cascade-delete orders when deleting a workspace.
    orders: Mapped[list[Order]] = relationship(
        back_populates="workspace", passive_deletes="all"
    )
    recovery_proposals: Mapped[list[RecoveryProposal]] = relationship(
        back_populates="workspace", cascade="all, delete-orphan"
    )


class HarvestLot(Base):
    """Perishable flower harvest lot with strict inventory conservation invariants."""

    __tablename__ = "harvest_lots"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_harvest_lots_workspace_id_id"),
        CheckConstraint(
            "flower_type IN ('marigold', 'rose', 'tuberose', 'jasmine', 'other')",
            name="harvest_lot_flower_type_valid",
        ),
        CheckConstraint(
            "storage_condition IN ('ambient', 'shaded', 'refrigerated')",
            name="harvest_lot_storage_condition_valid",
        ),
        CheckConstraint("total_kg >= 0", name="harvest_lot_total_kg_non_negative"),
        CheckConstraint(
            "available_kg >= 0", name="harvest_lot_available_kg_non_negative"
        ),
        CheckConstraint(
            "reserved_kg >= 0", name="harvest_lot_reserved_kg_non_negative"
        ),
        CheckConstraint(
            "confirmed_sold_kg >= 0",
            name="harvest_lot_confirmed_sold_kg_non_negative",
        ),
        CheckConstraint(
            "pending_external_offer_kg >= 0",
            name="harvest_lot_pending_external_offer_kg_non_negative",
        ),
        # Tight inventory conservation invariant (tolerates IEEE-754 double rounding
        # on SQLite ~1e-16 while rejecting drift >= 1 milligram across SQLite & Postgres).
        CheckConstraint(
            "ABS((available_kg + reserved_kg + confirmed_sold_kg + pending_external_offer_kg) - total_kg) < 0.000001",
            name="harvest_lot_inventory_conservation",
        ),
        CheckConstraint(
            "min_acceptable_price_per_kg >= 0",
            name="harvest_lot_min_price_non_negative",
        ),
        CheckConstraint(
            "fallback_net_per_kg >= 0",
            name="harvest_lot_fallback_net_non_negative",
        ),
        CheckConstraint("version >= 1", name="harvest_lot_version_positive"),
        CheckConstraint(
            "lat IS NULL OR (lat >= -90 AND lat <= 90)",
            name="harvest_lot_lat_range",
        ),
        CheckConstraint(
            "lng IS NULL OR (lng >= -180 AND lng <= 180)",
            name="harvest_lot_lng_range",
        ),
        CheckConstraint(
            "vision_gate2_clarity IS NULL OR vision_gate2_clarity IN ('sufficient', 'insufficient')",
            name="harvest_lot_vision_clarity_valid",
        ),
        CheckConstraint(
            "observed_condition IS NULL OR observed_condition IN "
            "('fresh', 'visibly_wilted', 'mixed_quality', 'damaged', 'uncertain', 'rejected')",
            name="harvest_lot_observed_condition_valid",
        ),
        CheckConstraint(
            "weather_humidity_pct IS NULL OR (weather_humidity_pct >= 0 AND weather_humidity_pct <= 100)",
            name="harvest_lot_weather_humidity_range",
        ),
        CheckConstraint(
            "weather_rain_mm IS NULL OR weather_rain_mm >= 0",
            name="harvest_lot_weather_rain_non_negative",
        ),
        CheckConstraint(
            "freshness_risk IS NULL OR freshness_risk IN ('lower_risk', 'elevated_risk', 'uncertain')",
            name="harvest_lot_freshness_risk_valid",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    client_request_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, unique=True
    )

    flower_type: Mapped[str] = mapped_column(String(32), nullable=False)
    total_kg: Mapped[Decimal] = mapped_column(QuantizedDecimal(10, 3), nullable=False)
    available_kg: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(10, 3), nullable=False
    )
    reserved_kg: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(10, 3), nullable=False, default=Decimal("0.000")
    )
    confirmed_sold_kg: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(10, 3), nullable=False, default=Decimal("0.000")
    )
    pending_external_offer_kg: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(10, 3), nullable=False, default=Decimal("0.000")
    )

    harvested_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    storage_condition: Mapped[str] = mapped_column(
        String(32), nullable=False, default=StorageCondition.AMBIENT.value
    )
    district: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lat: Mapped[float | None] = mapped_column(Float, nullable=True)
    lng: Mapped[float | None] = mapped_column(Float, nullable=True)
    min_acceptable_price_per_kg: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(12, 2), nullable=False, default=Decimal("0.00")
    )
    fallback_net_per_kg: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(12, 2), nullable=False, default=Decimal("0.00")
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    # Vision & Risk fields (populated after inspection)
    vision_gate1_is_flower: Mapped[bool | None] = mapped_column(Boolean, nullable=True)
    vision_gate2_clarity: Mapped[str | None] = mapped_column(String(32), nullable=True)
    observed_condition: Mapped[str | None] = mapped_column(String(32), nullable=True)
    visual_notes_en: Mapped[str | None] = mapped_column(Text, nullable=True)
    visual_notes_bn: Mapped[str | None] = mapped_column(Text, nullable=True)
    weather_temp_c: Mapped[float | None] = mapped_column(Float, nullable=True)
    weather_humidity_pct: Mapped[float | None] = mapped_column(Float, nullable=True)
    weather_rain_mm: Mapped[float | None] = mapped_column(Float, nullable=True)
    freshness_risk: Mapped[str | None] = mapped_column(String(32), nullable=True)
    risk_assumptions_json: Mapped[dict[str, Any] | list[Any] | None] = mapped_column(
        JSON, nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    workspace: Mapped[Workspace] = relationship(back_populates="harvest_lots")
    orders: Mapped[list[Order]] = relationship(
        back_populates="harvest_lot",
        foreign_keys="[Order.workspace_id, Order.harvest_lot_id]",
        overlaps="workspace,orders",
        passive_deletes="all",
    )
    recovery_proposals: Mapped[list[RecoveryProposal]] = relationship(
        back_populates="harvest_lot",
        foreign_keys="[RecoveryProposal.workspace_id, RecoveryProposal.harvest_lot_id]",
        overlaps="workspace,recovery_proposals",
        cascade="all, delete-orphan",
    )


class Buyer(Base):
    """Standing platform demand or farmer's own external local buyer contact."""

    __tablename__ = "buyers"
    __table_args__ = (
        UniqueConstraint("workspace_id", "id", name="uq_buyers_workspace_id_id"),
        CheckConstraint(
            "buyer_type IN ('standing_platform', 'external_farmer_contact')",
            name="buyer_type_valid",
        ),
        CheckConstraint(
            "flower_type IN ('marigold', 'rose', 'tuberose', 'jasmine', 'other')",
            name="buyer_flower_type_valid",
        ),
        CheckConstraint("price_per_kg >= 0", name="buyer_price_non_negative"),
        CheckConstraint(
            "variable_cost_per_kg >= 0", name="buyer_variable_cost_non_negative"
        ),
        CheckConstraint(
            "fixed_trip_cost >= 0", name="buyer_fixed_trip_cost_non_negative"
        ),
        CheckConstraint(
            "distance_km IS NULL OR distance_km >= 0",
            name="buyer_distance_non_negative",
        ),
        CheckConstraint(
            "max_capacity_kg >= 0", name="buyer_max_capacity_non_negative"
        ),
        CheckConstraint(
            "remaining_capacity_kg >= 0",
            name="buyer_remaining_capacity_non_negative",
        ),
        CheckConstraint(
            "remaining_capacity_kg <= max_capacity_kg",
            name="buyer_remaining_lte_max_capacity",
        ),
        # External farmer contacts can never auto-confirm on platform.
        CheckConstraint(
            "buyer_type != 'external_farmer_contact' OR auto_match_authorized = false",
            name="buyer_external_never_auto_match",
        ),
        CheckConstraint("version >= 1", name="buyer_version_positive"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    buyer_type: Mapped[str] = mapped_column(String(32), nullable=False)
    is_synthetic_demo: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    phone: Mapped[str | None] = mapped_column(String(32), nullable=True)
    flower_type: Mapped[str] = mapped_column(String(32), nullable=False)

    price_per_kg: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(12, 2), nullable=False
    )
    variable_cost_per_kg: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(12, 2), nullable=False, default=Decimal("0.00")
    )
    fixed_trip_cost: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(12, 2), nullable=False, default=Decimal("0.00")
    )
    distance_km: Mapped[float | None] = mapped_column(Float, nullable=True)

    max_capacity_kg: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(10, 3), nullable=False
    )
    remaining_capacity_kg: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(10, 3), nullable=False
    )
    deadline_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    auto_match_authorized: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    workspace: Mapped[Workspace] = relationship(back_populates="buyers")
    orders: Mapped[list[Order]] = relationship(
        back_populates="buyer",
        foreign_keys="[Order.workspace_id, Order.buyer_id]",
        overlaps="workspace,orders,harvest_lot",
        passive_deletes="all",
    )


class Order(Base):
    """Order or external pending offer linking a harvest lot and a buyer in the same workspace."""

    __tablename__ = "orders"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "harvest_lot_id"],
            ["harvest_lots.workspace_id", "harvest_lots.id"],
            ondelete="RESTRICT",
            name="fk_orders_workspace_harvest_lot",
        ),
        ForeignKeyConstraint(
            ["workspace_id", "buyer_id"],
            ["buyers.workspace_id", "buyers.id"],
            ondelete="RESTRICT",
            name="fk_orders_workspace_buyer",
        ),
        CheckConstraint("quantity_kg > 0", name="order_quantity_positive"),
        CheckConstraint("unit_price >= 0", name="order_unit_price_non_negative"),
        CheckConstraint(
            "fixed_trip_cost >= 0", name="order_fixed_trip_cost_non_negative"
        ),
        CheckConstraint(
            "variable_cost_per_kg >= 0",
            name="order_variable_cost_non_negative",
        ),
        CheckConstraint(
            "status IN ('platform_verified_confirmed', 'offer_pending_reply', "
            "'farmer_reported_external_accepted', 'cancelled', 'expired')",
            name="order_status_valid",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="RESTRICT"),
        nullable=False,
        index=True,
    )
    harvest_lot_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, index=True
    )
    buyer_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, index=True
    )

    quantity_kg: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(10, 3), nullable=False
    )
    unit_price: Mapped[Decimal] = mapped_column(QuantizedDecimal(12, 2), nullable=False)
    fixed_trip_cost: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(12, 2), nullable=False, default=Decimal("0.00")
    )
    variable_cost_per_kg: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(12, 2), nullable=False, default=Decimal("0.00")
    )
    expected_net_inr: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(14, 2), nullable=False
    )

    status: Mapped[str] = mapped_column(String(64), nullable=False)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow
    )

    workspace: Mapped[Workspace] = relationship(back_populates="orders")
    harvest_lot: Mapped[HarvestLot] = relationship(
        back_populates="orders",
        foreign_keys=[workspace_id, harvest_lot_id],
        overlaps="workspace,orders",
    )
    buyer: Mapped[Buyer] = relationship(
        back_populates="orders",
        foreign_keys=[workspace_id, buyer_id],
        overlaps="workspace,orders,harvest_lot",
    )


class RecoveryProposal(Base):
    """Optimizer-generated recovery proposal awaiting farmer approval or rejected."""

    __tablename__ = "recovery_proposals"
    __table_args__ = (
        ForeignKeyConstraint(
            ["workspace_id", "harvest_lot_id"],
            ["harvest_lots.workspace_id", "harvest_lots.id"],
            ondelete="CASCADE",
            name="fk_recovery_proposals_workspace_harvest_lot",
        ),
        CheckConstraint(
            "trigger_reason IN ('order_cancelled', 'surplus_risk', 'manual_recheck')",
            name="recovery_proposal_trigger_reason_valid",
        ),
        CheckConstraint(
            "unallocated_kg >= 0",
            name="recovery_proposal_unallocated_kg_non_negative",
        ),
        CheckConstraint(
            "status IN ('awaiting_farmer_approval', 'approved_executed', "
            "'rejected_by_farmer', 'stale_rejected', 'no_feasible_recovery')",
            name="recovery_proposal_status_valid",
        ),
        CheckConstraint(
            "fallback_remaining_kg >= 0",
            name="recovery_proposal_fallback_remaining_kg_non_negative",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workspaces.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    harvest_lot_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), nullable=False, index=True
    )

    trigger_reason: Mapped[str] = mapped_column(String(32), nullable=False)
    unallocated_kg: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(10, 3), nullable=False
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    allocations_json: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )

    total_net_inr: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(14, 2), nullable=False, default=Decimal("0.00")
    )
    fallback_remaining_kg: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(10, 3), nullable=False, default=Decimal("0.000")
    )
    fallback_net_inr: Mapped[Decimal] = mapped_column(
        QuantizedDecimal(14, 2), nullable=False, default=Decimal("0.00")
    )

    explanation_en: Mapped[str | None] = mapped_column(Text, nullable=True)
    explanation_bn: Mapped[str | None] = mapped_column(Text, nullable=True)
    explanation_hi: Mapped[str | None] = mapped_column(Text, nullable=True)

    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utcnow
    )

    workspace: Mapped[Workspace] = relationship(back_populates="recovery_proposals")
    harvest_lot: Mapped[HarvestLot] = relationship(
        back_populates="recovery_proposals",
        foreign_keys=[workspace_id, harvest_lot_id],
        overlaps="workspace,recovery_proposals",
    )
