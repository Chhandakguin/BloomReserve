"""Tests for locked schema initialization, SQLite/PostgreSQL compatibility,
foreign keys, and inventory/domain invariants.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import Engine, inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable

from app.config import Settings
from app.db.base import Base
from app.db.models import (
    Buyer,
    BuyerType,
    FlowerType,
    FreshnessRisk,
    HarvestLot,
    ObservedCondition,
    Order,
    OrderStatus,
    RecoveryProposal,
    RecoveryProposalStatus,
    StorageCondition,
    TriggerReason,
    VisionClarity,
    Workspace,
    WorkspaceMode,
)


def _future(hours: int = 6) -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=hours)


def _create_workspace(session: Session, mode: str = WorkspaceMode.DEMO_ISOLATED.value) -> Workspace:
    ws = Workspace(mode=mode)
    session.add(ws)
    session.flush()
    return ws


def _create_lot(
    session: Session,
    workspace_id: uuid.UUID,
    *,
    total_kg: Decimal = Decimal("100.000"),
    available_kg: Decimal = Decimal("100.000"),
    reserved_kg: Decimal = Decimal("0.000"),
    confirmed_sold_kg: Decimal = Decimal("0.000"),
    pending_external_offer_kg: Decimal = Decimal("0.000"),
    client_request_id: uuid.UUID | None = None,
    flower_type: str = FlowerType.MARIGOLD.value,
    storage_condition: str = StorageCondition.AMBIENT.value,
    min_acceptable_price_per_kg: Decimal = Decimal("40.00"),
    fallback_net_per_kg: Decimal = Decimal("15.00"),
) -> HarvestLot:
    lot = HarvestLot(
        workspace_id=workspace_id,
        client_request_id=client_request_id or uuid.uuid4(),
        flower_type=flower_type,
        total_kg=total_kg,
        available_kg=available_kg,
        reserved_kg=reserved_kg,
        confirmed_sold_kg=confirmed_sold_kg,
        pending_external_offer_kg=pending_external_offer_kg,
        storage_condition=storage_condition,
        district="Purba Medinipur",
        lat=22.40,
        lng=87.74,
        min_acceptable_price_per_kg=min_acceptable_price_per_kg,
        fallback_net_per_kg=fallback_net_per_kg,
    )
    session.add(lot)
    return lot


def _create_buyer(
    session: Session,
    workspace_id: uuid.UUID,
    *,
    buyer_type: str = BuyerType.STANDING_PLATFORM.value,
    auto_match_authorized: bool = True,
    max_capacity_kg: Decimal = Decimal("60.000"),
    remaining_capacity_kg: Decimal = Decimal("60.000"),
    price_per_kg: Decimal = Decimal("65.00"),
    variable_cost_per_kg: Decimal = Decimal("2.00"),
    fixed_trip_cost: Decimal = Decimal("150.00"),
    flower_type: str = FlowerType.MARIGOLD.value,
) -> Buyer:
    buyer = Buyer(
        workspace_id=workspace_id,
        name="Howrah Mallick Ghat Wholesaler",
        buyer_type=buyer_type,
        is_synthetic_demo=True,
        phone="+919800000001",
        flower_type=flower_type,
        price_per_kg=price_per_kg,
        variable_cost_per_kg=variable_cost_per_kg,
        fixed_trip_cost=fixed_trip_cost,
        distance_km=42.5,
        max_capacity_kg=max_capacity_kg,
        remaining_capacity_kg=remaining_capacity_kg,
        deadline_at=_future(8),
        expires_at=_future(4),
        auto_match_authorized=auto_match_authorized,
        is_active=True,
    )
    session.add(buyer)
    return buyer


def test_schema_tables_and_columns_initialized(db_engine: Engine) -> None:
    inspector = inspect(db_engine)
    tables = set(inspector.get_table_names())
    assert tables == {
        "workspaces",
        "harvest_lots",
        "buyers",
        "orders",
        "recovery_proposals",
    }

    lot_cols = {c["name"] for c in inspector.get_columns("harvest_lots")}
    expected_lot_cols = {
        "id",
        "workspace_id",
        "client_request_id",
        "flower_type",
        "total_kg",
        "available_kg",
        "reserved_kg",
        "confirmed_sold_kg",
        "pending_external_offer_kg",
        "harvested_at",
        "storage_condition",
        "district",
        "lat",
        "lng",
        "min_acceptable_price_per_kg",
        "fallback_net_per_kg",
        "version",
        "vision_gate1_is_flower",
        "vision_gate2_clarity",
        "observed_condition",
        "visual_notes_en",
        "visual_notes_bn",
        "weather_temp_c",
        "weather_humidity_pct",
        "weather_rain_mm",
        "freshness_risk",
        "risk_assumptions_json",
    }
    assert expected_lot_cols.issubset(lot_cols)

    buyer_cols = {c["name"] for c in inspector.get_columns("buyers")}
    assert {"expires_at", "deadline_at", "auto_match_authorized", "is_synthetic_demo", "version"}.issubset(
        buyer_cols
    )


def test_sqlite_foreign_keys_pragma_enabled(db_engine: Engine) -> None:
    with db_engine.connect() as conn:
        fk_enabled = conn.execute(text("PRAGMA foreign_keys")).scalar_one()
    assert fk_enabled == 1


def test_postgresql_ddl_compilation_compatibility() -> None:
    """Verify every locked table compiles cleanly to PostgreSQL DDL."""
    pg_dialect = postgresql.dialect()
    for table in Base.metadata.sorted_tables:
        ddl = str(CreateTable(table).compile(dialect=pg_dialect))
        assert f"CREATE TABLE {table.name}" in ddl
        assert "UUID" in ddl

    settings = Settings(database_url="postgres://user:pass@db.example.com:5432/postgres")
    assert settings.normalized_database_url.startswith("postgresql://")


def test_valid_full_graph_insert_and_roundtrip(db_session: Session) -> None:
    ws = _create_workspace(db_session)
    lot = _create_lot(
        db_session,
        ws.id,
        total_kg=Decimal("100.000"),
        available_kg=Decimal("60.000"),
        reserved_kg=Decimal("0.000"),
        confirmed_sold_kg=Decimal("40.000"),
        pending_external_offer_kg=Decimal("0.000"),
    )
    lot.vision_gate1_is_flower = True
    lot.vision_gate2_clarity = VisionClarity.SUFFICIENT.value
    lot.observed_condition = ObservedCondition.FRESH.value
    lot.freshness_risk = FreshnessRisk.LOWER_RISK.value
    lot.risk_assumptions_json = {"source": "ICAR + Open-Meteo"}
    db_session.flush()

    buyer = _create_buyer(db_session, ws.id)
    db_session.flush()

    order = Order(
        workspace_id=ws.id,
        harvest_lot_id=lot.id,
        buyer_id=buyer.id,
        quantity_kg=Decimal("40.000"),
        unit_price=Decimal("65.00"),
        fixed_trip_cost=Decimal("150.00"),
        variable_cost_per_kg=Decimal("2.00"),
        expected_net_inr=Decimal("2370.00"),
        status=OrderStatus.PLATFORM_VERIFIED_CONFIRMED.value,
        expires_at=_future(4),
    )
    proposal = RecoveryProposal(
        workspace_id=ws.id,
        harvest_lot_id=lot.id,
        trigger_reason=TriggerReason.ORDER_CANCELLED.value,
        unallocated_kg=Decimal("40.000"),
        status=RecoveryProposalStatus.AWAITING_FARMER_APPROVAL.value,
        allocations_json=[{"buyer_id": str(buyer.id), "q_i": 40.0}],
        total_net_inr=Decimal("2370.00"),
        fallback_remaining_kg=Decimal("0.000"),
        fallback_net_inr=Decimal("0.00"),
        expires_at=_future(1),
    )
    db_session.add_all([order, proposal])
    db_session.commit()

    fetched_lot = db_session.get(HarvestLot, lot.id)
    assert fetched_lot is not None
    assert fetched_lot.total_kg == Decimal("100.000")
    assert fetched_lot.risk_assumptions_json == {"source": "ICAR + Open-Meteo"}


def test_inventory_conservation_accepts_decimal_fractions(db_session: Session) -> None:
    """0.1 + 0.2 == 0.3 must not trigger false-positive CHECK failure on SQLite."""
    ws = _create_workspace(db_session)
    _create_lot(
        db_session,
        ws.id,
        total_kg=Decimal("0.300"),
        available_kg=Decimal("0.100"),
        reserved_kg=Decimal("0.200"),
        confirmed_sold_kg=Decimal("0.000"),
        pending_external_offer_kg=Decimal("0.000"),
    )
    db_session.commit()


def test_inventory_conservation_rejects_mismatch_on_insert_and_update(
    db_session: Session,
) -> None:
    ws = _create_workspace(db_session)
    _create_lot(
        db_session,
        ws.id,
        total_kg=Decimal("100.000"),
        available_kg=Decimal("60.000"),
        reserved_kg=Decimal("20.000"),
        confirmed_sold_kg=Decimal("10.000"),
        pending_external_offer_kg=Decimal("0.000"),  # sums to 90 != 100
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Valid insert followed by invalid update must also be rejected.
    ws2 = _create_workspace(db_session)
    lot = _create_lot(db_session, ws2.id)
    db_session.commit()

    lot.available_kg = Decimal("95.000")  # sum is now 95 != 100
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


@pytest.mark.parametrize(
    "overrides",
    [
        {"total_kg": Decimal("-1.000"), "available_kg": Decimal("-1.000")},
        {
            "total_kg": Decimal("10.000"),
            "available_kg": Decimal("12.000"),
            "reserved_kg": Decimal("-2.000"),
        },
        {
            "total_kg": Decimal("10.000"),
            "available_kg": Decimal("12.000"),
            "confirmed_sold_kg": Decimal("-2.000"),
        },
        {
            "total_kg": Decimal("10.000"),
            "available_kg": Decimal("12.000"),
            "pending_external_offer_kg": Decimal("-2.000"),
        },
        {"min_acceptable_price_per_kg": Decimal("-5.00")},
        {"fallback_net_per_kg": Decimal("-1.00")},
    ],
)
def test_inventory_and_price_non_negativity(
    db_session: Session, overrides: dict[str, Decimal]
) -> None:
    ws = _create_workspace(db_session)
    _create_lot(db_session, ws.id, **overrides)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_client_request_id_uniqueness_enforced(db_session: Session) -> None:
    ws = _create_workspace(db_session)
    req_id = uuid.uuid4()
    _create_lot(db_session, ws.id, client_request_id=req_id)
    db_session.commit()

    _create_lot(db_session, ws.id, client_request_id=req_id)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_foreign_keys_reject_orphans_and_restrict_order_parents(
    db_session: Session,
) -> None:
    # Orphan HarvestLot referencing nonexistent workspace
    _create_lot(db_session, uuid.uuid4())
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Orphan Buyer referencing nonexistent workspace
    _create_buyer(db_session, uuid.uuid4())
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Orphan Order referencing nonexistent lot/buyer
    ws = _create_workspace(db_session)
    db_session.add(
        Order(
            workspace_id=ws.id,
            harvest_lot_id=uuid.uuid4(),
            buyer_id=uuid.uuid4(),
            quantity_kg=Decimal("10.000"),
            unit_price=Decimal("50.00"),
            expected_net_inr=Decimal("500.00"),
            status=OrderStatus.PLATFORM_VERIFIED_CONFIRMED.value,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # ON DELETE RESTRICT prevents deleting a lot with existing orders
    ws2 = _create_workspace(db_session)
    lot = _create_lot(db_session, ws2.id)
    buyer = _create_buyer(db_session, ws2.id)
    db_session.flush()
    db_session.add(
        Order(
            workspace_id=ws2.id,
            harvest_lot_id=lot.id,
            buyer_id=buyer.id,
            quantity_kg=Decimal("10.000"),
            unit_price=Decimal("50.00"),
            expected_net_inr=Decimal("500.00"),
            status=OrderStatus.PLATFORM_VERIFIED_CONFIRMED.value,
        )
    )
    db_session.commit()

    db_session.delete(lot)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_buyer_capacity_and_external_auto_match_constraints(
    db_session: Session,
) -> None:
    ws = _create_workspace(db_session)

    # remaining_capacity_kg > max_capacity_kg must fail
    _create_buyer(
        db_session,
        ws.id,
        max_capacity_kg=Decimal("50.000"),
        remaining_capacity_kg=Decimal("60.000"),
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # external_farmer_contact with auto_match_authorized=True must fail
    ws2 = _create_workspace(db_session)
    _create_buyer(
        db_session,
        ws2.id,
        buyer_type=BuyerType.EXTERNAL_FARMER_CONTACT.value,
        auto_match_authorized=True,
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # external_farmer_contact with auto_match_authorized=False succeeds
    ws3 = _create_workspace(db_session)
    _create_buyer(
        db_session,
        ws3.id,
        buyer_type=BuyerType.EXTERNAL_FARMER_CONTACT.value,
        auto_match_authorized=False,
    )
    db_session.commit()


def test_enum_and_order_quantity_constraints(db_session: Session) -> None:
    # Invalid workspace mode
    db_session.add(Workspace(mode="invalid_mode"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Invalid order quantity_kg <= 0
    ws = _create_workspace(db_session)
    lot = _create_lot(db_session, ws.id)
    buyer = _create_buyer(db_session, ws.id)
    db_session.flush()
    db_session.add(
        Order(
            workspace_id=ws.id,
            harvest_lot_id=lot.id,
            buyer_id=buyer.id,
            quantity_kg=Decimal("0.000"),
            unit_price=Decimal("50.00"),
            expected_net_inr=Decimal("0.00"),
            status=OrderStatus.PLATFORM_VERIFIED_CONFIRMED.value,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Invalid recovery proposal status
    ws2 = _create_workspace(db_session)
    lot2 = _create_lot(db_session, ws2.id)
    db_session.flush()
    db_session.add(
        RecoveryProposal(
            workspace_id=ws2.id,
            harvest_lot_id=lot2.id,
            trigger_reason=TriggerReason.ORDER_CANCELLED.value,
            unallocated_kg=Decimal("10.000"),
            status="auto_confirmed_without_farmer",
            allocations_json=[],
            expires_at=_future(1),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
