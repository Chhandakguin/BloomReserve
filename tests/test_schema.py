"""Tests for locked schema initialization, SQLite/PostgreSQL compatibility,
composite workspace-scoped foreign keys, decimal precision, cascade safety,
and domain invariants.
"""

from __future__ import annotations

import tempfile
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import Engine, inspect, text
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError, StatementError
from sqlalchemy.orm import Session
from sqlalchemy.schema import CreateTable

from app.config import Settings, normalize_database_url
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
from app.db.session import create_db_engine, init_db


def _future(hours: int = 6) -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=hours)


def _create_workspace(
    session: Session, mode: str = WorkspaceMode.DEMO_ISOLATED.value
) -> Workspace:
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
    version: int = 1,
    lat: float | None = 22.40,
    lng: float | None = 87.74,
    vision_gate2_clarity: str | None = None,
    observed_condition: str | None = None,
    weather_humidity_pct: float | None = None,
    weather_rain_mm: float | None = None,
    freshness_risk: str | None = None,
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
        lat=lat,
        lng=lng,
        min_acceptable_price_per_kg=min_acceptable_price_per_kg,
        fallback_net_per_kg=fallback_net_per_kg,
        version=version,
        vision_gate2_clarity=vision_gate2_clarity,
        observed_condition=observed_condition,
        weather_humidity_pct=weather_humidity_pct,
        weather_rain_mm=weather_rain_mm,
        freshness_risk=freshness_risk,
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
    distance_km: float | None = 42.5,
    flower_type: str = FlowerType.MARIGOLD.value,
    version: int = 1,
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
        distance_km=distance_km,
        max_capacity_kg=max_capacity_kg,
        remaining_capacity_kg=remaining_capacity_kg,
        deadline_at=_future(8),
        expires_at=_future(4),
        auto_match_authorized=auto_match_authorized,
        is_active=True,
        version=version,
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
    assert {
        "expires_at",
        "deadline_at",
        "auto_match_authorized",
        "is_synthetic_demo",
        "version",
    }.issubset(buyer_cols)


def test_sqlite_foreign_keys_pragma_enabled(db_engine: Engine) -> None:
    with db_engine.connect() as conn:
        fk_enabled = conn.execute(text("PRAGMA foreign_keys")).scalar_one()
    assert fk_enabled == 1


def test_file_sqlite_enables_wal_and_foreign_keys() -> None:
    cache_dir = Path(".pytest_cache")
    cache_dir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache_dir) as temp_dir:
        db_file = Path(temp_dir) / "bloomreserve_wal.db"
        engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
        try:
            init_db(engine)
            with engine.connect() as conn:
                fk_enabled = conn.execute(text("PRAGMA foreign_keys")).scalar_one()
                journal_mode = conn.execute(text("PRAGMA journal_mode")).scalar_one()
            assert fk_enabled == 1
            assert str(journal_mode).lower() == "wal"
        finally:
            engine.dispose()


def test_postgresql_ddl_compilation_and_url_normalization() -> None:
    """Verify PostgreSQL DDL compilation (UUID, NUMERIC, CHECK, composite FKs) and URL normalization."""
    pg_dialect = postgresql.dialect()
    ddls: dict[str, str] = {}
    for table in Base.metadata.sorted_tables:
        ddl = str(CreateTable(table).compile(dialect=pg_dialect))
        ddls[table.name] = ddl
        assert f"CREATE TABLE {table.name}" in ddl
        assert "UUID" in ddl
        assert "CHECK" in ddl

    assert "NUMERIC(10, 3)" in ddls["harvest_lots"]
    assert "NUMERIC(12, 2)" in ddls["harvest_lots"]
    assert "FOREIGN KEY(workspace_id, harvest_lot_id) REFERENCES harvest_lots (workspace_id, id)" in ddls["orders"]
    assert "FOREIGN KEY(workspace_id, buyer_id) REFERENCES buyers (workspace_id, id)" in ddls["orders"]
    assert (
        "FOREIGN KEY(workspace_id, harvest_lot_id) REFERENCES harvest_lots (workspace_id, id)"
        in ddls["recovery_proposals"]
    )

    assert (
        normalize_database_url("postgres://user:pass@db.example.com:5432/postgres")
        == "postgresql+psycopg://user:pass@db.example.com:5432/postgres"
    )
    assert (
        normalize_database_url("postgresql://user:pass@db.example.com:5432/postgres")
        == "postgresql+psycopg://user:pass@db.example.com:5432/postgres"
    )
    assert (
        normalize_database_url("postgresql+psycopg://user:pass@db.example.com:5432/postgres")
        == "postgresql+psycopg://user:pass@db.example.com:5432/postgres"
    )
    assert (
        normalize_database_url("postgresql+asyncpg://user:pass@db.example.com:5432/postgres")
        == "postgresql+asyncpg://user:pass@db.example.com:5432/postgres"
    )
    settings = Settings(database_url="postgresql://user:pass@db.example.com:5432/postgres")
    assert settings.normalized_database_url.startswith("postgresql+psycopg://")


def test_settings_mask_secrets_with_secret_str() -> None:
    settings = Settings(
        session_secret_key="super-secret-signing-key",
        groq_api_key="gsk_test_secret_key",
        gnani_api_key="gnani_test_secret_key",
    )
    rendered = f"{settings!r} {settings}"
    assert "super-secret-signing-key" not in rendered
    assert "gsk_test_secret_key" not in rendered
    assert "gnani_test_secret_key" not in rendered
    assert settings.session_secret_key.get_secret_value() == "super-secret-signing-key"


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


def test_inventory_conservation_accepts_decimal_fractions_and_rejects_excess_scale(
    db_session: Session,
) -> None:
    """0.1 + 0.2 == 0.3 passes and preserves exact scale; sub-gram/sub-paisa scale is rejected."""
    ws = _create_workspace(db_session)
    lot = _create_lot(
        db_session,
        ws.id,
        total_kg=Decimal("0.300"),
        available_kg=Decimal("0.100"),
        reserved_kg=Decimal("0.200"),
        confirmed_sold_kg=Decimal("0.000"),
        pending_external_offer_kg=Decimal("0.000"),
    )
    db_session.commit()

    fetched = db_session.get(HarvestLot, lot.id)
    assert fetched is not None
    assert fetched.total_kg == Decimal("0.300")
    assert fetched.available_kg == Decimal("0.100")

    # Excess decimal precision (>3 decimal places for kg) is rejected by QuantizedDecimal.
    _create_lot(
        db_session,
        ws.id,
        total_kg=Decimal("10.0005"),
        available_kg=Decimal("10.0005"),
    )
    with pytest.raises(StatementError):
        db_session.commit()
    db_session.rollback()

    # Excess decimal precision (>2 decimal places for INR) is rejected by QuantizedDecimal.
    _create_lot(
        db_session,
        ws.id,
        min_acceptable_price_per_kg=Decimal("40.125"),
    )
    with pytest.raises(StatementError):
        db_session.commit()
    db_session.rollback()


def test_inventory_conservation_rejects_micro_drift_and_mismatches(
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

    # Even raw SQL bypassing QuantizedDecimal cannot smuggle 0.00001 kg drift.
    with pytest.raises(IntegrityError):
        db_session.execute(
            text(
                "UPDATE harvest_lots SET available_kg = 99.99999 WHERE id = :lot_id"
            ),
            {"lot_id": lot.id.hex},
        )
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


def test_cross_workspace_foreign_keys_rejected(db_session: Session) -> None:
    """Orders and RecoveryProposals cannot reference lots or buyers from another workspace."""
    ws_a = _create_workspace(db_session)
    ws_b = _create_workspace(db_session)
    lot_a = _create_lot(db_session, ws_a.id)
    lot_b = _create_lot(db_session, ws_b.id)
    buyer_a = _create_buyer(db_session, ws_a.id)
    buyer_b = _create_buyer(db_session, ws_b.id)
    db_session.commit()

    # Order in ws_a referencing lot_b (different workspace) must fail.
    db_session.add(
        Order(
            workspace_id=ws_a.id,
            harvest_lot_id=lot_b.id,
            buyer_id=buyer_a.id,
            quantity_kg=Decimal("10.000"),
            unit_price=Decimal("50.00"),
            expected_net_inr=Decimal("500.00"),
            status=OrderStatus.PLATFORM_VERIFIED_CONFIRMED.value,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Order in ws_a referencing buyer_b (different workspace) must fail.
    db_session.add(
        Order(
            workspace_id=ws_a.id,
            harvest_lot_id=lot_a.id,
            buyer_id=buyer_b.id,
            quantity_kg=Decimal("10.000"),
            unit_price=Decimal("50.00"),
            expected_net_inr=Decimal("500.00"),
            status=OrderStatus.PLATFORM_VERIFIED_CONFIRMED.value,
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # RecoveryProposal in ws_a referencing lot_b (different workspace) must fail.
    db_session.add(
        RecoveryProposal(
            workspace_id=ws_a.id,
            harvest_lot_id=lot_b.id,
            trigger_reason=TriggerReason.ORDER_CANCELLED.value,
            unallocated_kg=Decimal("10.000"),
            status=RecoveryProposalStatus.AWAITING_FARMER_APPROVAL.value,
            allocations_json=[],
            expires_at=_future(1),
        )
    )
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_foreign_keys_reject_orphans_and_preserve_order_history(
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

    # Workspace with orders: deleting lot, buyer, OR workspace is blocked (preserves order history)
    ws_with_order = _create_workspace(db_session)
    lot = _create_lot(db_session, ws_with_order.id)
    buyer = _create_buyer(db_session, ws_with_order.id)
    db_session.flush()
    db_session.add(
        Order(
            workspace_id=ws_with_order.id,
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

    db_session.delete(buyer)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    db_session.delete(ws_with_order)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    # Raw SQL workspace delete is also blocked when orders exist
    with pytest.raises(IntegrityError):
        db_session.execute(
            text("DELETE FROM workspaces WHERE id = :ws_id"),
            {"ws_id": ws_with_order.id.hex},
        )
        db_session.commit()
    db_session.rollback()

    # Workspace WITHOUT orders cascades cleanly to lots, buyers, and recovery proposals
    ws_clean = _create_workspace(db_session)
    clean_lot = _create_lot(db_session, ws_clean.id)
    clean_buyer = _create_buyer(db_session, ws_clean.id)
    db_session.flush()
    clean_proposal = RecoveryProposal(
        workspace_id=ws_clean.id,
        harvest_lot_id=clean_lot.id,
        trigger_reason=TriggerReason.SURPLUS_RISK.value,
        unallocated_kg=Decimal("10.000"),
        status=RecoveryProposalStatus.NO_FEASIBLE_RECOVERY.value,
        allocations_json=[],
        expires_at=_future(1),
    )
    db_session.add(clean_proposal)
    db_session.commit()

    db_session.delete(ws_clean)
    db_session.commit()

    assert db_session.get(Workspace, ws_clean.id) is None
    assert db_session.get(HarvestLot, clean_lot.id) is None
    assert db_session.get(Buyer, clean_buyer.id) is None
    assert db_session.get(RecoveryProposal, clean_proposal.id) is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"max_capacity_kg": Decimal("50.000"), "remaining_capacity_kg": Decimal("60.000")},
        {"max_capacity_kg": Decimal("-5.000"), "remaining_capacity_kg": Decimal("-5.000")},
        {"remaining_capacity_kg": Decimal("-1.000")},
        {"price_per_kg": Decimal("-10.00")},
        {"variable_cost_per_kg": Decimal("-1.00")},
        {"fixed_trip_cost": Decimal("-50.00")},
        {"distance_km": -2.5},
        {"buyer_type": "unauthorized_type"},
        {"flower_type": "tulip"},
        {"version": 0},
        {
            "buyer_type": BuyerType.EXTERNAL_FARMER_CONTACT.value,
            "auto_match_authorized": True,
        },
    ],
)
def test_buyer_constraints_enforced(
    db_session: Session, overrides: dict[str, object]
) -> None:
    ws = _create_workspace(db_session)
    _create_buyer(db_session, ws.id, **overrides)  # type: ignore[arg-type]
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_external_buyer_without_auto_match_succeeds(db_session: Session) -> None:
    ws = _create_workspace(db_session)
    _create_buyer(
        db_session,
        ws.id,
        buyer_type=BuyerType.EXTERNAL_FARMER_CONTACT.value,
        auto_match_authorized=False,
    )
    db_session.commit()


@pytest.mark.parametrize(
    "overrides",
    [
        {"flower_type": "orchid"},
        {"storage_condition": "frozen"},
        {"vision_gate2_clarity": "blurry"},
        {"observed_condition": "grade_a"},
        {"freshness_risk": "6_hours_left"},
        {"lat": 95.0},
        {"lng": -185.0},
        {"weather_humidity_pct": 120.0},
        {"weather_rain_mm": -0.5},
        {"version": 0},
    ],
)
def test_harvest_lot_domain_and_vision_constraints(
    db_session: Session, overrides: dict[str, object]
) -> None:
    ws = _create_workspace(db_session)
    _create_lot(db_session, ws.id, **overrides)  # type: ignore[arg-type]
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


@pytest.mark.parametrize(
    "order_overrides",
    [
        {"quantity_kg": Decimal("0.000")},
        {"quantity_kg": Decimal("-5.000")},
        {"unit_price": Decimal("-10.00")},
        {"fixed_trip_cost": Decimal("-1.00")},
        {"variable_cost_per_kg": Decimal("-1.00")},
        {"status": "auto_accepted"},
    ],
)
def test_order_constraints_enforced(
    db_session: Session, order_overrides: dict[str, object]
) -> None:
    ws = _create_workspace(db_session)
    lot = _create_lot(db_session, ws.id)
    buyer = _create_buyer(db_session, ws.id)
    db_session.flush()

    kwargs: dict[str, object] = {
        "workspace_id": ws.id,
        "harvest_lot_id": lot.id,
        "buyer_id": buyer.id,
        "quantity_kg": Decimal("10.000"),
        "unit_price": Decimal("50.00"),
        "fixed_trip_cost": Decimal("0.00"),
        "variable_cost_per_kg": Decimal("0.00"),
        "expected_net_inr": Decimal("500.00"),
        "status": OrderStatus.PLATFORM_VERIFIED_CONFIRMED.value,
    }
    kwargs.update(order_overrides)
    db_session.add(Order(**kwargs))  # type: ignore[arg-type]
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


@pytest.mark.parametrize(
    "proposal_overrides",
    [
        {"trigger_reason": "random_trigger"},
        {"unallocated_kg": Decimal("-1.000")},
        {"status": "auto_confirmed_without_farmer"},
        {"fallback_remaining_kg": Decimal("-0.500")},
    ],
)
def test_recovery_proposal_constraints_enforced(
    db_session: Session, proposal_overrides: dict[str, object]
) -> None:
    ws = _create_workspace(db_session)
    lot = _create_lot(db_session, ws.id)
    db_session.flush()

    kwargs: dict[str, object] = {
        "workspace_id": ws.id,
        "harvest_lot_id": lot.id,
        "trigger_reason": TriggerReason.ORDER_CANCELLED.value,
        "unallocated_kg": Decimal("10.000"),
        "status": RecoveryProposalStatus.AWAITING_FARMER_APPROVAL.value,
        "allocations_json": [],
        "fallback_remaining_kg": Decimal("0.000"),
        "expires_at": _future(1),
    }
    kwargs.update(proposal_overrides)
    db_session.add(RecoveryProposal(**kwargs))  # type: ignore[arg-type]
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_workspace_mode_constraint_enforced(db_session: Session) -> None:
    db_session.add(Workspace(mode="invalid_mode"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()


def test_in_memory_sqlite_explicitly_rejects_concurrent_and_overlapping_usage() -> None:
    """In-memory SQLite is restricted to sequential single-connection unit tests:
    - Multi-connection pool configuration fails fast with ValueError.
    - Overlapping checkout fails immediately with TimeoutError instead of silently
      sharing a StaticPool connection and losing writes.
    """
    from sqlalchemy.exc import TimeoutError as SATimeoutError
    from app.db.locks import atomic_write_transaction
    from app.db.session import create_session_factory

    with pytest.raises(ValueError, match="sequential single-connection"):
        create_db_engine("sqlite:///:memory:", pool_size=2)
    with pytest.raises(ValueError, match="sequential single-connection"):
        create_db_engine("sqlite:///:memory:", max_overflow=1)

    engine = create_db_engine("sqlite:///:memory:")
    init_db(engine)
    session_factory = create_session_factory(engine)
    try:
        session_a = session_factory()
        session_b = session_factory()
        try:
            with atomic_write_transaction(session_a):
                session_a.add(Workspace(mode=WorkspaceMode.DEMO_ISOLATED.value))
                session_a.flush()

                # Unsupported overlapping session checkout is explicitly rejected immediately.
                with pytest.raises(SATimeoutError):
                    session_b.execute(text("SELECT 1"))
        finally:
            session_b.close()
            session_a.close()

        # Sequential checkout works cleanly and Session A's committed write is preserved.
        with session_factory() as check_session:
            count = check_session.execute(
                text("SELECT count(*) FROM workspaces")
            ).scalar_one()
            assert count == 1
    finally:
        engine.dispose()


def test_overlapping_file_sqlite_wal_sessions_preserve_committed_writes() -> None:
    """Regression: Against the supported concurrent SQLite configuration (temporary
    file-based SQLite with WAL), overlapping Session B `SELECT 1` + `close()` never
    rolls back Session A's uncommitted write, and concurrent writers persist all rows.
    """
    from concurrent.futures import ThreadPoolExecutor
    import threading
    from app.db.locks import atomic_write_transaction
    from app.db.session import create_session_factory

    cache_dir = Path(".pytest_cache")
    cache_dir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache_dir) as temp_dir:
        db_file = Path(temp_dir) / "overlapping_wal.db"
        engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
        init_db(engine)
        session_factory = create_session_factory(engine)
        try:
            # 1. Overlapping Session A inside atomic_write_transaction + Session B SELECT 1 & close
            session_a = session_factory()
            session_b = session_factory()
            try:
                with atomic_write_transaction(session_a):
                    session_a.add(Workspace(mode=WorkspaceMode.DEMO_ISOLATED.value))
                    session_a.flush()

                    assert session_b.execute(text("SELECT 1")).scalar_one() == 1
                    session_b.close()
            finally:
                session_a.close()

            with session_factory() as check_session:
                count = check_session.execute(
                    text("SELECT count(*) FROM workspaces")
                ).scalar_one()
                assert count == 1

            # 2. Multi-thread concurrent writes on file-based SQLite WAL
            barrier = threading.Barrier(4)

            def _write_worker(_i: int) -> None:
                with session_factory() as s:
                    barrier.wait()
                    with atomic_write_transaction(s):
                        s.add(Workspace(mode=WorkspaceMode.DEMO_ISOLATED.value))

            with ThreadPoolExecutor(max_workers=4) as pool:
                list(pool.map(_write_worker, range(4)))

            with session_factory() as check_session:
                count = check_session.execute(
                    text("SELECT count(*) FROM workspaces")
                ).scalar_one()
                assert count == 5
        finally:
            engine.dispose()


@pytest.mark.parametrize(
    "unsupported_url",
    [
        # Codex exact URI reproduction (shared-cache in-memory bypass)
        "sqlite:///file:memdb1?mode=memory&cache=shared&uri=true",
        "sqlite:///file:memdb1?mode=memory&cache=shared",
        "sqlite:///file:memdb1",
        "sqlite:////file:memdb1",
        "sqlite:///:memory:?cache=shared",
        "sqlite:///./test.db?uri=true",
        "sqlite:///:MEMORY:",
        "sqlite:///",
        "sqlite://localhost/test.db",
        "sqlite+pysqlite:///:memory:",
        "sqlite+pysqlite:///./test.db",
        "sqlite+aiosqlite:///./test.db",
        "postgresql+asyncpg://user:secret-pw-should-not-leak@localhost:5432/postgres",
        "postgresql+psycopg2://user:secret-pw-should-not-leak@localhost:5432/postgres",
        "mysql+pymysql://user:secret-pw-should-not-leak@localhost:3306/db",
        "",
        "not-a-valid-url",
    ],
)
def test_strict_database_url_validation_rejects_unsupported_uris_and_drivers(
    unsupported_url: str,
) -> None:
    """Reject alternative SQLite URIs, query params, and unsupported drivers before engine creation."""
    with pytest.raises(ValueError) as exc_info:
        create_db_engine(unsupported_url)
    assert "secret-pw-should-not-leak" not in str(exc_info.value)


def test_strict_database_url_validation_accepts_documented_boundaries() -> None:
    """Verify all documented SQLite and PostgreSQL URL configurations are classified accurately."""
    from app.db.session import parse_and_validate_database_url

    # Supported in-memory SQLite forms (both enforce single-connection QueuePool)
    for mem_url in ("sqlite://", "sqlite:///:memory:"):
        parsed, mode = parse_and_validate_database_url(mem_url)
        assert mode == "sqlite_memory"
        assert parsed.drivername == "sqlite"
        eng = create_db_engine(mem_url)
        try:
            assert eng.pool.size() == 1
        finally:
            eng.dispose()

    # Supported file-based SQLite forms
    for file_url in (
        "sqlite:///./bloomreserve.db",
        "sqlite:///D:/Coding/code_clash/BloomReserve/test.db",
    ):
        parsed, mode = parse_and_validate_database_url(file_url)
        assert mode == "sqlite_file"
        assert parsed.drivername == "sqlite"

    # Supported PostgreSQL forms (including query options like sslmode)
    for pg_url in (
        "postgres://u:p@localhost:5432/postgres",
        "postgresql://u:p@localhost:5432/postgres?sslmode=require",
        "postgresql+psycopg://u:p@localhost:5432/postgres?sslmode=require",
    ):
        parsed, mode = parse_and_validate_database_url(pg_url)
        assert mode == "postgresql"
        assert parsed.drivername == "postgresql+psycopg"
        if "sslmode=require" in pg_url:
            assert parsed.query.get("sslmode") == "require"
