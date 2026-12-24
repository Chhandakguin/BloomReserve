"""Phase 1.5 Live PostgreSQL (Supabase) Integration Validation Suite.

Executes against an isolated PostgreSQL schema (`br_phase1_5_test`) using
synthetic records only. Never touches or deletes existing schemas/data and
never logs or exposes database credentials.

Covers:
- Isolated schema creation, search_path persistence across rollbacks, native types & `/health`
- Supabase Row-Level Security (RLS) default-deny & Data API (`anon`, `authenticated`) privilege isolation
- Database constraints: inventory conservation, Decimal scale, composite workspace FKs, `ON DELETE RESTRICT`
- Independent-connection concurrency (`SELECT ... FOR UPDATE` & `READ COMMITTED` unique-insert race):
  concurrent order placement, buyer-capacity race, concurrent cancellation, concurrent approval,
  order-vs-approval race, and concurrent duplicate `client_request_id` harvest creation
- Stale proposal revalidation (`stale_rejected`), mid-transaction rollback, and external offer conservation
"""

from __future__ import annotations

from collections.abc import Callable, Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import io
import json
import os
import re
import threading
import uuid

from fastapi.testclient import TestClient
from PIL import Image
from pydantic import SecretStr
import pytest
from sqlalchemy import Engine, inspect, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError, OperationalError, StatementError
from sqlalchemy.orm import Session, sessionmaker

from app.auth.tokens import SessionContext, SessionRole
from app.config import Settings, normalize_database_url
from app.db.base import utcnow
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
from app.db.session import create_db_engine, create_session_factory, init_db
from app.main import create_app
from app.risk import WeatherFetchResult, WeatherObservation
from app.services.transactions import (
    ConflictOperationError,
    ValidationOperationError,
    approve_recovery_proposal,
    cancel_order_and_propose_recovery,
    create_buyer_record,
    create_harvest_lot_idempotent,
    place_buyer_order,
    propose_recovery_for_lot,
    update_buyer_record,
)

_ISOLATED_SCHEMA_RE = re.compile(r"^br_[a-z0-9_]{4,50}$")
ISOLATED_PG_SCHEMA = (
    os.environ.get("POSTGRES_TEST_SCHEMA", "").strip()
    or f"br_phase2_pg_{uuid.uuid4().hex[:10]}"
)
assert _ISOLATED_SCHEMA_RE.fullmatch(ISOLATED_PG_SCHEMA), (
    f"Refusing to run against non-isolated schema: {ISOLATED_PG_SCHEMA!r}"
)
EXPECTED_TABLES = {
    "workspaces",
    "harvest_lots",
    "buyers",
    "orders",
    "recovery_proposals",
}


class SchemaOwnershipError(RuntimeError):
    """Raised when exclusive creation or validation of an isolated PG test schema fails."""


def _default_pg_init_db(engine: Engine, schema_name: str) -> None:
    init_db(engine, schema=schema_name)


@contextmanager
def exclusive_postgres_test_schema(
    engine: Engine,
    schema_name: str,
    *,
    init_fn: Callable[[Engine, str], None] = _default_pg_init_db,
) -> Generator[Engine, None, None]:
    """Create an isolated PostgreSQL test schema exclusively and drop ONLY if created by this run.

    Ownership invariants (PG-01):
    1. Rejects any schema name outside `^br_[a-z0-9_]{4,50}$` before touching the database.
    2. Executes `CREATE SCHEMA "<schema>"` WITHOUT `IF NOT EXISTS` so pre-existing schemas
       abort immediately with `SchemaOwnershipError` and are never dropped.
    3. Enables `DROP SCHEMA ... CASCADE` in `finally` ONLY after `CREATE SCHEMA` commits
       successfully in this run (`created_by_run = True`).
    4. If `init_fn` or test execution fails after exclusive creation, cleans up the newly
       created schema and re-raises.
    """
    if not isinstance(schema_name, str) or not _ISOLATED_SCHEMA_RE.fullmatch(schema_name):
        raise SchemaOwnershipError(
            f"Refusing to operate on non-isolated schema name: {schema_name!r}"
        )

    created_by_run = False
    try:
        with engine.connect() as conn:
            public_before = list(
                conn.execute(
                    text(
                        "SELECT tablename FROM pg_tables "
                        "WHERE schemaname = 'public' ORDER BY tablename"
                    )
                )
                .scalars()
                .all()
            )

        # Exclusive creation: NO `IF NOT EXISTS`. Any pre-existing schema fails here.
        try:
            with engine.connect() as create_conn:
                create_conn.execute(text(f'CREATE SCHEMA "{schema_name}"'))
                create_conn.commit()
            created_by_run = True
        except DBAPIError as exc:
            raise SchemaOwnershipError(
                f"Exclusive creation of isolated schema {schema_name!r} failed "
                f"(schema may already exist): {type(exc).__name__}"
            ) from exc

        init_fn(engine, schema_name)

        with engine.connect() as conn:
            public_after = list(
                conn.execute(
                    text(
                        "SELECT tablename FROM pg_tables "
                        "WHERE schemaname = 'public' ORDER BY tablename"
                    )
                )
                .scalars()
                .all()
            )
        assert public_before == public_after, "public schema must remain untouched"

        yield engine

        with engine.connect() as conn:
            public_end = list(
                conn.execute(
                    text(
                        "SELECT tablename FROM pg_tables "
                        "WHERE schemaname = 'public' ORDER BY tablename"
                    )
                )
                .scalars()
                .all()
            )
        assert public_before == public_end, "public schema must remain untouched"
    finally:
        if created_by_run:
            with engine.connect() as cleanup_conn:
                cleanup_conn.execute(
                    text(f'DROP SCHEMA IF EXISTS "{schema_name}" CASCADE')
                )
                cleanup_conn.commit()
                remaining = cleanup_conn.execute(
                    text(
                        "SELECT schema_name FROM information_schema.schemata "
                        "WHERE schema_name = :schema"
                    ),
                    {"schema": schema_name},
                ).scalar_one_or_none()
                assert remaining is None, f"Failed to drop isolated schema {schema_name}"


def _resolve_postgres_url() -> str | None:
    raw = os.environ.get("POSTGRES_TEST_URL") or Settings().normalized_database_url
    normalized = normalize_database_url(raw)
    if normalized.startswith("postgresql"):
        return normalized
    return None


def _future_dt(hours: int = 4) -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=hours)


def _make_contexts(ws_id: uuid.UUID) -> tuple[SessionContext, SessionContext]:
    now = utcnow()
    farmer_ctx = SessionContext(
        workspace_id=ws_id,
        role=SessionRole.FARMER,
        mode=WorkspaceMode.DEMO_ISOLATED,
        issued_at=now,
        expires_at=now + timedelta(hours=2),
        token_id=f"pg-farmer-{ws_id.hex[:8]}",
    )
    buyer_ctx = SessionContext(
        workspace_id=ws_id,
        role=SessionRole.BUYER,
        mode=WorkspaceMode.DEMO_ISOLATED,
        issued_at=now,
        expires_at=now + timedelta(hours=2),
        token_id=f"pg-buyer-{ws_id.hex[:8]}",
    )
    return farmer_ctx, buyer_ctx


def _assert_lot_conserved_orm(lot: HarvestLot) -> None:
    assert lot.available_kg >= Decimal("0.000")
    assert lot.reserved_kg >= Decimal("0.000")
    assert lot.confirmed_sold_kg >= Decimal("0.000")
    assert lot.pending_external_offer_kg >= Decimal("0.000")
    assert (
        lot.available_kg
        + lot.reserved_kg
        + lot.confirmed_sold_kg
        + lot.pending_external_offer_kg
        == lot.total_kg
    )


@pytest.fixture(scope="module")
def pg_engine() -> Generator[Engine, None, None]:
    pg_url = _resolve_postgres_url()
    if pg_url is None:
        pytest.skip("PostgreSQL DATABASE_URL is not configured")

    # Bounded pool well within Supabase Session Pooler limits (max_connections=60).
    engine = create_db_engine(
        pg_url,
        schema=ISOLATED_PG_SCHEMA,
        pool_size=8,
        max_overflow=4,
    )
    try:
        try:
            with exclusive_postgres_test_schema(engine, ISOLATED_PG_SCHEMA) as ready_engine:
                yield ready_engine
        except OperationalError as exc:
            pytest.fail(
                f"PostgreSQL connection unreachable ({type(exc).__name__}); "
                "ensure network access is available.",
                pytrace=False,
            )
        except SchemaOwnershipError as exc:
            pytest.fail(str(exc), pytrace=False)
    finally:
        engine.dispose()


@pytest.fixture(scope="module")
def pg_session_factory(pg_engine: Engine) -> sessionmaker[Session]:
    return create_session_factory(pg_engine)


def test_pg_schema_creation_native_types_and_health(
    pg_engine: Engine, pg_session_factory: sessionmaker[Session]
) -> None:
    # Verify search_path persists across session rollback on pooled connections
    with pg_session_factory() as db:
        assert db.execute(text("SELECT current_schema()")).scalar_one() == ISOLATED_PG_SCHEMA
        db.rollback()
        assert db.execute(text("SELECT current_schema()")).scalar_one() == ISOLATED_PG_SCHEMA

    inspector = inspect(pg_engine)
    tables = set(inspector.get_table_names(schema=ISOLATED_PG_SCHEMA))
    assert EXPECTED_TABLES.issubset(tables)

    # Verify native PostgreSQL column types in information_schema
    with pg_engine.connect() as conn:
        col_types = dict(
            conn.execute(
                text(
                    "SELECT column_name, data_type FROM information_schema.columns "
                    "WHERE table_schema = :schema AND table_name = 'harvest_lots'"
                ),
                {"schema": ISOLATED_PG_SCHEMA},
            ).all()
        )
    assert col_types["id"] == "uuid"
    assert col_types["workspace_id"] == "uuid"
    assert col_types["total_kg"] == "numeric"
    assert col_types["min_acceptable_price_per_kg"] == "numeric"
    assert col_types["harvested_at"] == "timestamp with time zone"
    assert col_types["risk_assumptions_json"] in {"json", "jsonb"}

    # Verify FastAPI /health against live PostgreSQL engine
    pg_test_settings = Settings(
        app_env="test",
        session_secret_key=SecretStr("pg-integration-test-hmac-secret-key-2026"),
    )
    app = create_app(engine=pg_engine, settings=pg_test_settings)
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
        body = resp.json()
        assert body["status"] == "ok"
        assert body["database"]["status"] == "ok"
        assert body["database"]["dialect"] == "postgresql"


def test_pg_rls_and_supabase_data_api_isolation(
    pg_engine: Engine, pg_session_factory: sessionmaker[Session]
) -> None:
    # Seed one synthetic workspace & harvest lot in the isolated schema so RLS filtering is non-vacuous
    with pg_session_factory() as db:
        ws = Workspace(mode=WorkspaceMode.DEMO_ISOLATED.value)
        db.add(ws)
        db.commit()
        farmer_ctx, _ = _make_contexts(ws.id)
        create_harvest_lot_idempotent(
            db,
            farmer_ctx,
            client_request_id=uuid.uuid4(),
            flower_type=FlowerType.MARIGOLD,
            total_kg=Decimal("50.000"),
            min_acceptable_price_per_kg=Decimal("35.00"),
            fallback_net_per_kg=Decimal("10.00"),
        )

    with pg_engine.connect() as conn:
        # 1. Verify RLS is enabled on all 5 tables with zero permissive policies for anon/authenticated
        rls_rows = dict(
            conn.execute(
                text(
                    "SELECT tablename, rowsecurity FROM pg_tables "
                    "WHERE schemaname = :schema"
                ),
                {"schema": ISOLATED_PG_SCHEMA},
            ).all()
        )
        for tbl in EXPECTED_TABLES:
            assert rls_rows.get(tbl) is True, f"RLS must be enabled on {tbl}"

        policies = conn.execute(
            text(
                "SELECT policyname, tablename, roles FROM pg_policies "
                "WHERE schemaname = :schema"
            ),
            {"schema": ISOLATED_PG_SCHEMA},
        ).all()
        assert policies == [], f"Expected default-deny (0 policies), found {policies}"

        # 2. Check Data API roles (`anon`, `authenticated`) have zero schema/table privileges
        existing_roles = set(
            conn.execute(
                text(
                    "SELECT rolname FROM pg_roles WHERE rolname IN ('anon', 'authenticated')"
                )
            )
            .scalars()
            .all()
        )
        assert {"anon", "authenticated"}.issubset(existing_roles)

        for role_name in ("anon", "authenticated"):
            has_usage = conn.execute(
                text("SELECT has_schema_privilege(:r, :s, 'USAGE')"),
                {"r": role_name, "s": ISOLATED_PG_SCHEMA},
            ).scalar_one()
            assert has_usage is False

            for tbl in EXPECTED_TABLES:
                qualified = f"{ISOLATED_PG_SCHEMA}.{tbl}"
                for priv in ("SELECT", "INSERT", "UPDATE", "DELETE"):
                    has_priv = conn.execute(
                        text("SELECT has_table_privilege(:r, :t, :p)"),
                        {"r": role_name, "t": qualified, "p": priv},
                    ).scalar_one()
                    assert has_priv is False, f"{role_name} must not have {priv} on {qualified}"
        conn.rollback()

    # 3. Barrier 1 live test: `SET LOCAL ROLE anon` is blocked at schema/privilege boundary
    with pg_engine.connect() as conn:
        trans = conn.begin()
        try:
            conn.execute(text("SET LOCAL ROLE anon"))
            with pytest.raises(DBAPIError):
                conn.execute(
                    text(f'SELECT count(*) FROM "{ISOLATED_PG_SCHEMA}"."harvest_lots"')
                )
        finally:
            trans.rollback()

    # 4. Barrier 2 live test (Defense-in-Depth): Even if table privileges were granted
    # (simulating Supabase `public` default_acls), RLS default-deny hides all rows (0 returned)
    # and rejects INSERTs for both `anon` and `authenticated`!
    for role_name in ("anon", "authenticated"):
        with pg_engine.connect() as conn:
            trans = conn.begin()
            try:
                total_as_owner = conn.execute(
                    text(f'SELECT count(*) FROM "{ISOLATED_PG_SCHEMA}"."harvest_lots"')
                ).scalar_one()
                assert total_as_owner >= 1

                conn.execute(
                    text(f'GRANT USAGE ON SCHEMA "{ISOLATED_PG_SCHEMA}" TO "{role_name}"')
                )
                conn.execute(
                    text(
                        f'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES '
                        f'IN SCHEMA "{ISOLATED_PG_SCHEMA}" TO "{role_name}"'
                    )
                )
                conn.execute(text(f'SET LOCAL ROLE "{role_name}"'))

                visible_rows = conn.execute(
                    text(f'SELECT count(*) FROM "{ISOLATED_PG_SCHEMA}"."harvest_lots"')
                ).scalar_one()
                assert visible_rows == 0, f"RLS failed: {role_name} saw {visible_rows} rows"

                sp = conn.begin_nested()
                with pytest.raises(DBAPIError):
                    conn.execute(
                        text(
                            f'INSERT INTO "{ISOLATED_PG_SCHEMA}"."workspaces" '
                            f"(id, mode, created_at) VALUES (:id, 'demo_isolated', now())"
                        ),
                        {"id": uuid.uuid4()},
                    )
                sp.rollback()
            finally:
                trans.rollback()

    # Confirm rollback left zero grants behind
    with pg_engine.connect() as conn:
        assert (
            conn.execute(
                text("SELECT has_schema_privilege('anon', :s, 'USAGE')"),
                {"s": ISOLATED_PG_SCHEMA},
            ).scalar_one()
            is False
        )
        conn.rollback()


def test_pg_database_constraints_precision_and_composite_fks(
    pg_session_factory: sessionmaker[Session],
) -> None:
    with pg_session_factory() as db:
        ws_a = Workspace(mode=WorkspaceMode.DEMO_ISOLATED.value)
        ws_b = Workspace(mode=WorkspaceMode.DEMO_ISOLATED.value)
        db.add_all([ws_a, ws_b])
        db.commit()

        # 1. Valid fractional Decimal conservation (0.100 + 0.200 == 0.300) & TIMESTAMPTZ UTC roundtrip
        req_id = uuid.uuid4()
        lot_a = HarvestLot(
            workspace_id=ws_a.id,
            client_request_id=req_id,
            flower_type=FlowerType.MARIGOLD.value,
            total_kg=Decimal("0.300"),
            available_kg=Decimal("0.100"),
            reserved_kg=Decimal("0.200"),
            confirmed_sold_kg=Decimal("0.000"),
            pending_external_offer_kg=Decimal("0.000"),
            storage_condition=StorageCondition.REFRIGERATED.value,
            min_acceptable_price_per_kg=Decimal("40.00"),
            fallback_net_per_kg=Decimal("12.50"),
        )
        lot_b = HarvestLot(
            workspace_id=ws_b.id,
            client_request_id=uuid.uuid4(),
            flower_type=FlowerType.MARIGOLD.value,
            total_kg=Decimal("50.000"),
            available_kg=Decimal("50.000"),
            storage_condition=StorageCondition.AMBIENT.value,
            min_acceptable_price_per_kg=Decimal("35.00"),
            fallback_net_per_kg=Decimal("10.00"),
        )
        buyer_a = Buyer(
            workspace_id=ws_a.id,
            name="PG Synthetic Buyer A",
            buyer_type=BuyerType.STANDING_PLATFORM.value,
            is_synthetic_demo=True,
            flower_type=FlowerType.MARIGOLD.value,
            price_per_kg=Decimal("65.00"),
            variable_cost_per_kg=Decimal("2.00"),
            fixed_trip_cost=Decimal("50.00"),
            max_capacity_kg=Decimal("40.000"),
            remaining_capacity_kg=Decimal("40.000"),
            deadline_at=_future_dt(6),
            expires_at=_future_dt(3),
            auto_match_authorized=True,
            is_active=True,
        )
        buyer_b = Buyer(
            workspace_id=ws_b.id,
            name="PG Synthetic Buyer B",
            buyer_type=BuyerType.STANDING_PLATFORM.value,
            is_synthetic_demo=True,
            flower_type=FlowerType.MARIGOLD.value,
            price_per_kg=Decimal("65.00"),
            variable_cost_per_kg=Decimal("2.00"),
            fixed_trip_cost=Decimal("50.00"),
            max_capacity_kg=Decimal("40.000"),
            remaining_capacity_kg=Decimal("40.000"),
            deadline_at=_future_dt(6),
            expires_at=_future_dt(3),
            auto_match_authorized=True,
            is_active=True,
        )
        db.add_all([lot_a, lot_b, buyer_a, buyer_b])
        db.commit()

        db.expire_all()
        fetched_lot_a = db.get(HarvestLot, lot_a.id)
        assert fetched_lot_a is not None
        assert fetched_lot_a.total_kg == Decimal("0.300")
        assert fetched_lot_a.harvested_at.tzinfo is not None

        # 2. Inventory conservation violation rejected by PostgreSQL CHECK constraint
        bad_lot = HarvestLot(
            workspace_id=ws_a.id,
            client_request_id=uuid.uuid4(),
            flower_type=FlowerType.MARIGOLD.value,
            total_kg=Decimal("10.000"),
            available_kg=Decimal("9.999"),
            storage_condition=StorageCondition.AMBIENT.value,
        )
        db.add(bad_lot)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # 3. Excess decimal scale rejected by QuantizedDecimal
        excess_lot = HarvestLot(
            workspace_id=ws_a.id,
            client_request_id=uuid.uuid4(),
            flower_type=FlowerType.MARIGOLD.value,
            total_kg=Decimal("10.0005"),
            available_kg=Decimal("10.0005"),
            storage_condition=StorageCondition.AMBIENT.value,
        )
        db.add(excess_lot)
        with pytest.raises(StatementError):
            db.commit()
        db.rollback()

        # 4. Duplicate client_request_id rejected
        dup_lot = HarvestLot(
            workspace_id=ws_a.id,
            client_request_id=req_id,
            flower_type=FlowerType.MARIGOLD.value,
            total_kg=Decimal("10.000"),
            available_kg=Decimal("10.000"),
            storage_condition=StorageCondition.AMBIENT.value,
        )
        db.add(dup_lot)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # 5. External contact with auto_match_authorized=True rejected by PostgreSQL CHECK
        bad_ext = Buyer(
            workspace_id=ws_a.id,
            name="Bad External",
            buyer_type=BuyerType.EXTERNAL_FARMER_CONTACT.value,
            is_synthetic_demo=True,
            flower_type=FlowerType.MARIGOLD.value,
            price_per_kg=Decimal("60.00"),
            max_capacity_kg=Decimal("20.000"),
            remaining_capacity_kg=Decimal("20.000"),
            deadline_at=_future_dt(6),
            expires_at=_future_dt(3),
            auto_match_authorized=True,
            is_active=True,
        )
        db.add(bad_ext)
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # 6. Cross-workspace composite foreign keys rejected on Order and RecoveryProposal
        db.add(
            Order(
                workspace_id=ws_a.id,
                harvest_lot_id=lot_b.id,  # ws_b!
                buyer_id=buyer_a.id,
                quantity_kg=Decimal("0.100"),
                unit_price=Decimal("65.00"),
                expected_net_inr=Decimal("6.50"),
                status=OrderStatus.PLATFORM_VERIFIED_CONFIRMED.value,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        db.add(
            Order(
                workspace_id=ws_a.id,
                harvest_lot_id=lot_a.id,
                buyer_id=buyer_b.id,  # ws_b!
                quantity_kg=Decimal("0.100"),
                unit_price=Decimal("65.00"),
                expected_net_inr=Decimal("6.50"),
                status=OrderStatus.PLATFORM_VERIFIED_CONFIRMED.value,
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        db.add(
            RecoveryProposal(
                workspace_id=ws_a.id,
                harvest_lot_id=lot_b.id,  # ws_b!
                trigger_reason=TriggerReason.MANUAL_RECHECK.value,
                unallocated_kg=Decimal("10.000"),
                status=RecoveryProposalStatus.NO_FEASIBLE_RECOVERY.value,
                allocations_json=[],
                expires_at=_future_dt(1),
            )
        )
        with pytest.raises(IntegrityError):
            db.commit()
        db.rollback()

        # 7. ON DELETE RESTRICT preserves order history against lot, buyer, or workspace deletion
        valid_ord = Order(
            workspace_id=ws_a.id,
            harvest_lot_id=lot_a.id,
            buyer_id=buyer_a.id,
            quantity_kg=Decimal("0.100"),
            unit_price=Decimal("65.00"),
            expected_net_inr=Decimal("6.50"),
            status=OrderStatus.PLATFORM_VERIFIED_CONFIRMED.value,
        )
        db.add(valid_ord)
        db.commit()

        for target_cls, target_id in (
            (HarvestLot, lot_a.id),
            (Buyer, buyer_a.id),
            (Workspace, ws_a.id),
        ):
            obj = db.get(target_cls, target_id)
            assert obj is not None
            db.delete(obj)
            with pytest.raises(IntegrityError):
                db.commit()
            db.rollback()


def test_pg_concurrent_orders_cancellations_approvals_races_and_duplicate_harvests(
    pg_session_factory: sessionmaker[Session],
) -> None:
    """Live PostgreSQL multi-connection concurrency validation using SELECT ... FOR UPDATE."""
    with pg_session_factory() as seed_db:
        ws = Workspace(mode=WorkspaceMode.DEMO_ISOLATED.value)
        seed_db.add(ws)
        seed_db.commit()
        ws_id = ws.id

    farmer_ctx, buyer_ctx = _make_contexts(ws_id)

    # --- Race 1: 6 concurrent identical client_request_id harvest creations ---
    shared_req_id = uuid.uuid4()
    bar_harvest = threading.Barrier(6)

    def _harvest_worker(_i: int) -> tuple[uuid.UUID, bool]:
        with pg_session_factory() as worker_db:
            bar_harvest.wait()
            lot, created = create_harvest_lot_idempotent(
                worker_db,
                farmer_ctx,
                client_request_id=shared_req_id,
                flower_type=FlowerType.MARIGOLD,
                total_kg=Decimal("100.000"),
                min_acceptable_price_per_kg=Decimal("35.00"),
                fallback_net_per_kg=Decimal("10.00"),
            )
            return lot.id, created

    with ThreadPoolExecutor(max_workers=6) as pool:
        harvest_outcomes = list(pool.map(_harvest_worker, range(6)))

    unique_lot_ids = {r[0] for r in harvest_outcomes}
    assert len(unique_lot_ids) == 1
    assert sum(1 for r in harvest_outcomes if r[1]) == 1
    lot_id = next(iter(unique_lot_ids))

    # Seed 6 synthetic buyers (60 kg capacity each)
    buyer_ids: list[uuid.UUID] = []
    with pg_session_factory() as seed_db:
        for idx in range(6):
            b = create_buyer_record(
                seed_db,
                buyer_ctx,
                name=f"PG-ConcurrentBuyer-{idx}",
                buyer_type=BuyerType.STANDING_PLATFORM,
                flower_type=FlowerType.MARIGOLD,
                price_per_kg=Decimal("65.00"),
                variable_cost_per_kg=Decimal("2.00"),
                fixed_trip_cost=Decimal("50.00"),
                max_capacity_kg=Decimal("60.000"),
                remaining_capacity_kg=Decimal("60.000"),
                deadline_at=_future_dt(6),
                expires_at=_future_dt(3),
                auto_match_authorized=True,
            )
            buyer_ids.append(b.id)

    # --- Race 2: 6 concurrent 60 kg orders on a 100 kg lot (SELECT ... FOR UPDATE) ---
    bar_order = threading.Barrier(6)

    def _order_worker(b_id: uuid.UUID) -> str:
        with pg_session_factory() as worker_db:
            bar_order.wait()
            try:
                ord_row, _, _ = place_buyer_order(
                    worker_db,
                    buyer_ctx,
                    harvest_lot_id=lot_id,
                    buyer_id=b_id,
                    quantity_kg=Decimal("60.000"),
                )
                return f"ok:{ord_row.id}"
            except ConflictOperationError:
                return "conflict"

    with ThreadPoolExecutor(max_workers=6) as pool:
        order_outcomes = list(pool.map(_order_worker, buyer_ids))

    order_oks = [x for x in order_outcomes if x.startswith("ok:")]
    assert len(order_oks) == 1, f"Expected 1 order winner, got {order_outcomes}"
    assert order_outcomes.count("conflict") == 5
    winning_order_id = uuid.UUID(order_oks[0].split(":", 1)[1])

    with pg_session_factory() as chk_db:
        lot_chk = chk_db.get(HarvestLot, lot_id)
        assert lot_chk is not None
        _assert_lot_conserved_orm(lot_chk)
        assert lot_chk.available_kg == Decimal("40.000")
        assert lot_chk.confirmed_sold_kg == Decimal("60.000")

    # --- Race 3: 5 concurrent cancellations of that 60 kg order ---
    bar_cancel = threading.Barrier(5)

    def _cancel_worker(_i: int) -> str:
        with pg_session_factory() as worker_db:
            bar_cancel.wait()
            try:
                _, _, prop, _ = cancel_order_and_propose_recovery(
                    worker_db,
                    buyer_ctx,
                    order_id=winning_order_id,
                )
                return f"ok:{prop.id}"
            except ConflictOperationError:
                return "conflict"

    with ThreadPoolExecutor(max_workers=5) as pool:
        cancel_outcomes = list(pool.map(_cancel_worker, range(5)))

    cancel_oks = [x for x in cancel_outcomes if x.startswith("ok:")]
    assert len(cancel_oks) == 1, f"Expected 1 cancel winner, got {cancel_outcomes}"
    assert cancel_outcomes.count("conflict") == 4
    proposal_id = uuid.UUID(cancel_oks[0].split(":", 1)[1])

    with pg_session_factory() as chk_db:
        lot_chk = chk_db.get(HarvestLot, lot_id)
        assert lot_chk is not None
        _assert_lot_conserved_orm(lot_chk)
        assert lot_chk.available_kg == Decimal("100.000")
        assert lot_chk.confirmed_sold_kg == Decimal("0.000")

    # --- Race 4: 6 concurrent approvals of the same recovery proposal ---
    bar_approve = threading.Barrier(6)

    def _approve_worker(_i: int) -> str:
        with pg_session_factory() as worker_db:
            bar_approve.wait()
            try:
                res = approve_recovery_proposal(
                    worker_db,
                    farmer_ctx,
                    proposal_id=proposal_id,
                )
                return f"ok:{len(res.orders)}"
            except ConflictOperationError:
                return "conflict"

    with ThreadPoolExecutor(max_workers=6) as pool:
        approve_outcomes = list(pool.map(_approve_worker, range(6)))

    approve_oks = [x for x in approve_outcomes if x.startswith("ok:")]
    assert len(approve_oks) == 1, f"Expected 1 approval winner, got {approve_outcomes}"
    assert approve_outcomes.count("conflict") == 5

    with pg_session_factory() as chk_db:
        lot_chk = chk_db.get(HarvestLot, lot_id)
        prop_chk = chk_db.get(RecoveryProposal, proposal_id)
        assert lot_chk is not None and prop_chk is not None
        _assert_lot_conserved_orm(lot_chk)
        assert prop_chk.status == RecoveryProposalStatus.APPROVED_EXECUTED.value
        assert lot_chk.available_kg == Decimal("0.000")
        assert lot_chk.confirmed_sold_kg == Decimal("100.000")

    # --- Race 5: Direct Buyer Order (70 kg) vs Farmer Approval (60 kg) race + Buyer-Capacity race ---
    with pg_session_factory() as seed_db:
        lot2, _ = create_harvest_lot_idempotent(
            seed_db,
            farmer_ctx,
            client_request_id=uuid.uuid4(),
            flower_type=FlowerType.ROSE,
            total_kg=Decimal("100.000"),
            min_acceptable_price_per_kg=Decimal("40.00"),
            fallback_net_per_kg=Decimal("10.00"),
        )
        lot2_id = lot2.id
        create_buyer_record(
            seed_db,
            buyer_ctx,
            name="PG Rose Auto Buyer (60 kg)",
            buyer_type=BuyerType.STANDING_PLATFORM,
            flower_type=FlowerType.ROSE,
            price_per_kg=Decimal("75.00"),
            variable_cost_per_kg=Decimal("2.00"),
            fixed_trip_cost=Decimal("50.00"),
            max_capacity_kg=Decimal("60.000"),
            remaining_capacity_kg=Decimal("60.000"),
            deadline_at=_future_dt(6),
            expires_at=_future_dt(3),
            auto_match_authorized=True,
        )
        b_portal = create_buyer_record(
            seed_db,
            buyer_ctx,
            name="PG Rose Direct Buyer (70 kg)",
            buyer_type=BuyerType.STANDING_PLATFORM,
            flower_type=FlowerType.ROSE,
            price_per_kg=Decimal("70.00"),
            variable_cost_per_kg=Decimal("2.00"),
            fixed_trip_cost=Decimal("50.00"),
            max_capacity_kg=Decimal("70.000"),
            remaining_capacity_kg=Decimal("70.000"),
            deadline_at=_future_dt(6),
            expires_at=_future_dt(3),
            auto_match_authorized=False,
        )
        b_portal_id = b_portal.id
        prop2, _ = propose_recovery_for_lot(seed_db, farmer_ctx, harvest_lot_id=lot2_id)
        prop2_id = prop2.id

    bar_race = threading.Barrier(2)

    def _race_order() -> str:
        with pg_session_factory() as worker_db:
            bar_race.wait()
            try:
                place_buyer_order(
                    worker_db,
                    buyer_ctx,
                    harvest_lot_id=lot2_id,
                    buyer_id=b_portal_id,
                    quantity_kg=Decimal("70.000"),
                )
                return "order_won"
            except ConflictOperationError:
                return "order_conflict"

    def _race_approve() -> str:
        with pg_session_factory() as worker_db:
            bar_race.wait()
            try:
                approve_recovery_proposal(
                    worker_db,
                    farmer_ctx,
                    proposal_id=prop2_id,
                )
                return "approve_won"
            except ConflictOperationError:
                return "approve_conflict"

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_o = pool.submit(_race_order)
        f_a = pool.submit(_race_approve)
        race_res = {f_o.result(), f_a.result()}

    assert race_res in [
        {"order_won", "approve_conflict"},
        {"approve_won", "order_conflict"},
    ], f"Unexpected race outcome: {race_res}"

    with pg_session_factory() as chk_db:
        lot2_chk = chk_db.get(HarvestLot, lot2_id)
        prop2_chk = chk_db.get(RecoveryProposal, prop2_id)
        assert lot2_chk is not None and prop2_chk is not None
        _assert_lot_conserved_orm(lot2_chk)
        if "order_won" in race_res:
            assert lot2_chk.confirmed_sold_kg == Decimal("70.000")
            assert prop2_chk.status == RecoveryProposalStatus.STALE_REJECTED.value
        else:
            assert lot2_chk.confirmed_sold_kg == Decimal("60.000")
            assert prop2_chk.status == RecoveryProposalStatus.APPROVED_EXECUTED.value

    # --- Race 6: 5 concurrent 30 kg orders on a 40 kg buyer (Buyer Capacity FOR UPDATE) ---
    with pg_session_factory() as seed_db:
        big_lot, _ = create_harvest_lot_idempotent(
            seed_db,
            farmer_ctx,
            client_request_id=uuid.uuid4(),
            flower_type=FlowerType.TUBEROSE,
            total_kg=Decimal("200.000"),
            min_acceptable_price_per_kg=Decimal("40.00"),
            fallback_net_per_kg=Decimal("10.00"),
        )
        big_lot_id = big_lot.id
        cap_buyer = create_buyer_record(
            seed_db,
            buyer_ctx,
            name="PG Limited Capacity Buyer (40 kg)",
            buyer_type=BuyerType.STANDING_PLATFORM,
            flower_type=FlowerType.TUBEROSE,
            price_per_kg=Decimal("80.00"),
            variable_cost_per_kg=Decimal("2.00"),
            fixed_trip_cost=Decimal("50.00"),
            max_capacity_kg=Decimal("40.000"),
            remaining_capacity_kg=Decimal("40.000"),
            deadline_at=_future_dt(6),
            expires_at=_future_dt(3),
            auto_match_authorized=True,
        )
        cap_buyer_id = cap_buyer.id

    bar_cap = threading.Barrier(5)

    def _cap_worker(_i: int) -> str:
        with pg_session_factory() as worker_db:
            bar_cap.wait()
            try:
                place_buyer_order(
                    worker_db,
                    buyer_ctx,
                    harvest_lot_id=big_lot_id,
                    buyer_id=cap_buyer_id,
                    quantity_kg=Decimal("30.000"),
                )
                return "ok"
            except ConflictOperationError:
                return "conflict"

    with ThreadPoolExecutor(max_workers=5) as pool:
        cap_outcomes = list(pool.map(_cap_worker, range(5)))

    assert cap_outcomes.count("ok") == 1
    assert cap_outcomes.count("conflict") == 4

    with pg_session_factory() as chk_db:
        b_chk = chk_db.get(Buyer, cap_buyer_id)
        l_chk = chk_db.get(HarvestLot, big_lot_id)
        assert b_chk is not None and b_chk.remaining_capacity_kg == Decimal("10.000")
        assert l_chk is not None and l_chk.confirmed_sold_kg == Decimal("30.000")
        _assert_lot_conserved_orm(l_chk)


def test_pg_stale_proposals_rollback_and_external_offer_conservation(
    pg_session_factory: sessionmaker[Session],
) -> None:
    with pg_session_factory() as db:
        ws = Workspace(mode=WorkspaceMode.DEMO_ISOLATED.value)
        db.add(ws)
        db.commit()
        ws_id = ws.id

    farmer_ctx, buyer_ctx = _make_contexts(ws_id)

    with pg_session_factory() as db:
        lot, _ = create_harvest_lot_idempotent(
            db,
            farmer_ctx,
            client_request_id=uuid.uuid4(),
            flower_type=FlowerType.JASMINE,
            total_kg=Decimal("40.000"),
            min_acceptable_price_per_kg=Decimal("40.00"),
            fallback_net_per_kg=Decimal("10.00"),
        )
        standing_b = create_buyer_record(
            db,
            buyer_ctx,
            name="PG Jasmine Standing (25 kg)",
            buyer_type=BuyerType.STANDING_PLATFORM,
            flower_type=FlowerType.JASMINE,
            price_per_kg=Decimal("70.00"),
            variable_cost_per_kg=Decimal("2.00"),
            fixed_trip_cost=Decimal("50.00"),
            max_capacity_kg=Decimal("25.000"),
            remaining_capacity_kg=Decimal("25.000"),
            deadline_at=_future_dt(6),
            expires_at=_future_dt(3),
            auto_match_authorized=True,
        )
        external_b = create_buyer_record(
            db,
            farmer_ctx,
            name="PG Jasmine Local Contact (15 kg)",
            buyer_type=BuyerType.EXTERNAL_FARMER_CONTACT,
            flower_type=FlowerType.JASMINE,
            price_per_kg=Decimal("65.00"),
            variable_cost_per_kg=Decimal("1.00"),
            fixed_trip_cost=Decimal("30.00"),
            max_capacity_kg=Decimal("15.000"),
            remaining_capacity_kg=Decimal("15.000"),
            deadline_at=_future_dt(6),
            expires_at=_future_dt(3),
            auto_match_authorized=False,
        )

        # 1. Stale proposal rejection on live PostgreSQL: mutate price after snapshot
        stale_prop, _ = propose_recovery_for_lot(db, farmer_ctx, harvest_lot_id=lot.id)
        update_buyer_record(
            db,
            buyer_ctx,
            standing_b.id,
            updates={"price_per_kg": Decimal("68.00")},
        )
        with pytest.raises(ConflictOperationError) as exc_info:
            approve_recovery_proposal(db, farmer_ctx, proposal_id=stale_prop.id)
        assert exc_info.value.proposal_status == RecoveryProposalStatus.STALE_REJECTED.value

        db.expire_all()
        reloaded_stale = db.get(RecoveryProposal, stale_prop.id)
        reloaded_lot = db.get(HarvestLot, lot.id)
        assert (
            reloaded_stale is not None
            and reloaded_stale.status == RecoveryProposalStatus.STALE_REJECTED.value
        )
        assert reloaded_lot is not None and reloaded_lot.available_kg == Decimal("40.000")
        assert (
            db.scalars(select(Order).where(Order.workspace_id == ws_id)).all() == []
        )

        # 2. Stale proposal rejection on proposal expiry
        exp_prop, _ = propose_recovery_for_lot(db, farmer_ctx, harvest_lot_id=lot.id)
        with pytest.raises(ConflictOperationError) as exp_exc:
            approve_recovery_proposal(
                db,
                farmer_ctx,
                proposal_id=exp_prop.id,
                now=_future_dt(24),
            )
        assert "proposal_expired" in exp_exc.value.reasons

        # 3. Atomic mid-transaction rollback after flush on live PostgreSQL
        rb_prop, _ = propose_recovery_for_lot(db, farmer_ctx, harvest_lot_id=lot.id)

        def _crash_after_flush() -> None:
            raise RuntimeError("simulated PostgreSQL crash before commit")

        with pytest.raises(RuntimeError, match="simulated PostgreSQL crash"):
            approve_recovery_proposal(
                db,
                farmer_ctx,
                proposal_id=rb_prop.id,
                before_commit_hook=_crash_after_flush,
            )

        db.expire_all()
        rb_prop_chk = db.get(RecoveryProposal, rb_prop.id)
        rb_lot_chk = db.get(HarvestLot, lot.id)
        assert (
            rb_prop_chk is not None
            and rb_prop_chk.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL.value
        )
        assert rb_lot_chk is not None and rb_lot_chk.available_kg == Decimal("40.000")
        assert (
            db.scalars(select(Order).where(Order.workspace_id == ws_id)).all() == []
        )

        # 4. Valid approval of mixed standing + external contact preserves conservation & revenue separation
        approved = approve_recovery_proposal(db, farmer_ctx, proposal_id=rb_prop.id)
        # Standing: 25 * (68 - 2) - 50 = 1600.00 (confirmed)
        # External: 15 * (65 - 1) - 30 = 930.00 (offer_pending_reply, NEVER confirmed)
        assert approved.confirmed_revenue_inr == Decimal("1600.00")
        assert approved.pending_external_offer_net_inr == Decimal("930.00")

        db.expire_all()
        final_lot = db.get(HarvestLot, lot.id)
        assert final_lot is not None
        _assert_lot_conserved_orm(final_lot)
        assert final_lot.available_kg == Decimal("0.000")
        assert final_lot.confirmed_sold_kg == Decimal("25.000")
        assert final_lot.pending_external_offer_kg == Decimal("15.000")

        orders_by_buyer = {
            o.buyer_id: o.status
            for o in db.scalars(select(Order).where(Order.workspace_id == ws_id)).all()
        }
        assert (
            orders_by_buyer[standing_b.id]
            == OrderStatus.PLATFORM_VERIFIED_CONFIRMED.value
        )
        assert (
            orders_by_buyer[external_b.id] == OrderStatus.OFFER_PENDING_REPLY.value
        )


def test_pg_replay_mismatch_null_patch_and_post_lock_expiry(
    pg_session_factory: sessionmaker[Session],
) -> None:
    """Live PostgreSQL regression for replay input comparison, null PATCH guard,
    and post-lock `SELECT ... FOR UPDATE` expiry revalidation.
    """
    import time
    from app.db.locks import atomic_write_transaction, for_update_query

    with pg_session_factory() as db:
        ws = Workspace(mode=WorkspaceMode.DEMO_ISOLATED.value)
        db.add(ws)
        db.commit()
        ws_id = ws.id

    farmer_ctx, buyer_ctx = _make_contexts(ws_id)

    # 1. Idempotent replay rejects changed district/lat/lng/harvested_at on PostgreSQL
    req_id = uuid.uuid4()
    t1 = datetime(2026, 12, 24, 6, 30, 0, tzinfo=timezone.utc)
    t2 = datetime(2026, 12, 24, 7, 30, 0, tzinfo=timezone.utc)
    with pg_session_factory() as db:
        lot, created = create_harvest_lot_idempotent(
            db,
            farmer_ctx,
            client_request_id=req_id,
            flower_type=FlowerType.MARIGOLD,
            total_kg=Decimal("50.000"),
            storage_condition=StorageCondition.AMBIENT,
            harvested_at=t1,
            district="Purba Medinipur",
            lat=22.4,
            lng=87.74,
            min_acceptable_price_per_kg=Decimal("40.00"),
            fallback_net_per_kg=Decimal("15.00"),
        )
        assert created is True
        lot_id = lot.id

        for bad_kwargs in (
            {"district": "Howrah"},
            {"lat": 22.6},
            {"lng": 88.3},
            {"harvested_at": t2},
        ):
            params = {
                "client_request_id": req_id,
                "flower_type": FlowerType.MARIGOLD,
                "total_kg": Decimal("50.000"),
                "storage_condition": StorageCondition.AMBIENT,
                "harvested_at": t1,
                "district": "Purba Medinipur",
                "lat": 22.4,
                "lng": 87.74,
                "min_acceptable_price_per_kg": Decimal("40.00"),
                "fallback_net_per_kg": Decimal("15.00"),
            }
            params.update(bad_kwargs)
            with pytest.raises(ConflictOperationError):
                create_harvest_lot_idempotent(db, farmer_ctx, **params)  # type: ignore[arg-type]

        # 2. Explicit null in buyer update raises ValidationOperationError (422, not 500)
        exp_soon = utcnow() + timedelta(seconds=1.5)
        buyer = create_buyer_record(
            db,
            buyer_ctx,
            name="PG Post-Lock Expiry Buyer",
            buyer_type=BuyerType.STANDING_PLATFORM,
            flower_type=FlowerType.MARIGOLD,
            price_per_kg=Decimal("65.00"),
            variable_cost_per_kg=Decimal("2.00"),
            fixed_trip_cost=Decimal("40.00"),
            max_capacity_kg=Decimal("30.000"),
            remaining_capacity_kg=Decimal("30.000"),
            deadline_at=_future_dt(4),
            expires_at=exp_soon,
            auto_match_authorized=True,
        )
        buyer_id = buyer.id
        with pytest.raises(ValidationOperationError):
            update_buyer_record(
                db, buyer_ctx, buyer_id, updates={"remaining_capacity_kg": None}
            )

    # 3. Post-lock expiry under live PostgreSQL `SELECT ... FOR UPDATE` contention:
    # Holder locks `HarvestLot` past `buyer.expires_at`; order worker enters BEFORE expiry,
    # blocks on `FOR UPDATE`, then rejects with `buyer_demand_expired` after acquiring lock!
    lock_held = threading.Event()
    worker_started = threading.Event()

    def _pg_hold_lot_lock() -> None:
        with pg_session_factory() as hold_db:
            with atomic_write_transaction(hold_db):
                hold_db.scalars(
                    for_update_query(
                        select(HarvestLot).where(HarvestLot.id == lot_id), hold_db
                    )
                ).first()
                lock_held.set()
                worker_started.wait(timeout=10.0)
                while utcnow() <= exp_soon + timedelta(milliseconds=200):
                    time.sleep(0.1)

    def _pg_place_before_expiry() -> list[str]:
        lock_held.wait(timeout=10.0)
        worker_started.set()
        with pg_session_factory() as worker_db:
            try:
                place_buyer_order(
                    worker_db,
                    buyer_ctx,
                    harvest_lot_id=lot_id,
                    buyer_id=buyer_id,
                    quantity_kg=Decimal("20.000"),
                )
                return ["unexpected_success"]
            except ConflictOperationError as exc:
                return exc.reasons

    with ThreadPoolExecutor(max_workers=2) as pool:
        fh = pool.submit(_pg_hold_lot_lock)
        fo = pool.submit(_pg_place_before_expiry)
        fh.result()
        reasons = fo.result()

    assert "buyer_demand_expired" in reasons


def test_pg_phase2_inspection_concurrency_stale_proposal_and_explanations(
    pg_engine: Engine,
    pg_session_factory: sessionmaker[Session],
) -> None:
    """Verify Phase 2 BR02/BR03 inspection persistence, lock-free concurrency, stale rejection & BR12 explanations on PostgreSQL."""
    img = Image.new("RGB", (128, 128), color=(255, 190, 20))
    img_buf = io.BytesIO()
    img.save(img_buf, format="JPEG", quality=85)
    jpeg_bytes = img_buf.getvalue()

    block_weather = threading.Event()
    weather_entered = threading.Event()
    should_block = [False]

    class MockVision:
        def inspect_image_json(self, *args: object, **kwargs: object) -> tuple[str, float]:
            return (
                json.dumps(
                    {
                        "is_flower_harvest": True,
                        "image_clarity": "sufficient",
                        "detected_flower_type": "marigold",
                        "observed_condition": "fresh",
                        "visible_cues": ["bright_petals"],
                    }
                ),
                12.0,
            )

    class MockWeather:
        def fetch_current(
            self,
            *,
            lat: float,
            lng: float,
            timeout_seconds: float,
            max_stale_minutes: int,
        ) -> WeatherFetchResult:
            if should_block[0]:
                weather_entered.set()
                block_weather.wait(timeout=10.0)
            now = utcnow()
            return WeatherFetchResult(
                status="ok",
                coordinate_source="district_lookup",
                latitude=lat,
                longitude=lng,
                observation=WeatherObservation(
                    temperature_c=21.0,
                    humidity_pct=62.0,
                    precipitation_mm=0.0,
                    observed_at=now,
                    fetched_at=now,
                    latitude=lat,
                    longitude=lng,
                    timezone_label="UTC",
                ),
            )

    settings = Settings(
        app_env="test",
        database_url=str(pg_engine.url),
        db_schema=ISOLATED_PG_SCHEMA,
        session_secret_key=SecretStr("pg-phase2-test-secret-key-32chars!!"),
    )
    app = create_app(
        engine=pg_engine,
        settings=settings,
        vision_client=MockVision(),
        weather_client=MockWeather(),
        tts_client=None,
    )

    with TestClient(app) as client:
        farmer_sess = client.post("/api/sessions/demo", json={"role": "farmer"}).json()
        fh = {"Authorization": f"Bearer {farmer_sess['access_token']}"}
        client.cookies.clear()
        buyer_sess = client.post(
            "/api/sessions/demo/switch-role", headers=fh, json={"role": "buyer"}
        ).json()
        bh = {"Authorization": f"Bearer {buyer_sess['access_token']}"}
        client.cookies.clear()

        # 1. Create lot with Hindi district ("जलपाईगुड़ी जिला") & run Phase 2 BR02+BR03 inspection
        lot = client.post(
            "/api/harvests",
            headers=fh,
            json={
                "client_request_id": str(uuid.uuid4()),
                "flower_type": "marigold",
                "total_kg": "50.000",
                "storage_condition": "shaded",
                "district": "जलपाईगुड़ी जिला",
                "min_acceptable_price_per_kg": "30.00",
                "fallback_net_per_kg": "15.00",
            },
        ).json()
        lot_id = lot["id"]

        r_insp = client.post(
            f"/api/harvests/{lot_id}/inspect",
            headers=fh,
            files={"image": ("marigold.jpg", jpeg_bytes, "image/jpeg")},
        )
        assert r_insp.status_code == 200
        insp = r_insp.json()
        assert insp["observed_condition"] == "fresh"
        assert insp["freshness_risk"] == "lower_risk"
        assert insp["weather_temp_c"] == 21.0
        assert insp["risk_assumptions"]["research_reference"]["doi"] == "10.56093/ijas.v94i2.142634"
        assert insp["harvest_lot"]["version"] == 2

        # Buyer view omits private pricing, vision, weather, and risk fields on PostgreSQL
        buyer_lot = client.get(f"/api/harvests/{lot_id}", headers=bh).json()
        assert "min_acceptable_price_per_kg" not in buyer_lot
        assert "freshness_risk" not in buyer_lot
        assert "weather_temp_c" not in buyer_lot

        # 2. Concurrent inspection vs buyer order on live PostgreSQL:
        #    External I/O runs outside DB locks so buyer order commits (version 2 -> 3),
        #    and inspection detects version drift and aborts cleanly with 409!
        buyer_order_partner = client.post(
            "/api/buyers",
            headers=bh,
            json={
                "name": "PG Concurrent Order Buyer",
                "buyer_type": "standing_platform",
                "flower_type": "marigold",
                "price_per_kg": "50.00",
                "variable_cost_per_kg": "2.00",
                "fixed_trip_cost": "20.00",
                "max_capacity_kg": "35.000",
                "remaining_capacity_kg": "35.000",
                "deadline_at": _future_dt(6).isoformat(),
                "expires_at": _future_dt(4).isoformat(),
                "auto_match_authorized": True,
            },
        ).json()
        client.post(
            "/api/buyers",
            headers=fh,
            json={
                "name": "PG External Trader",
                "buyer_type": "external_farmer_contact",
                "flower_type": "marigold",
                "price_per_kg": "45.00",
                "variable_cost_per_kg": "1.00",
                "fixed_trip_cost": "10.00",
                "max_capacity_kg": "15.000",
                "remaining_capacity_kg": "15.000",
                "deadline_at": _future_dt(6).isoformat(),
                "expires_at": _future_dt(4).isoformat(),
                "auto_match_authorized": False,
            },
        )

        should_block[0] = True

        def _slow_inspect() -> int:
            # Avoid `with TestClient(app)` which would re-run lifespan `init_db` DDL over WAN.
            c_insp = TestClient(app)
            res = c_insp.post(
                f"/api/harvests/{lot_id}/inspect",
                headers=fh,
                files={"image": ("marigold.jpg", jpeg_bytes, "image/jpeg")},
            )
            return res.status_code

        with ThreadPoolExecutor(max_workers=1) as pool:
            fut = pool.submit(_slow_inspect)
            assert weather_entered.wait(timeout=20.0)
            r_ord = client.post(
                "/api/orders",
                headers=bh,
                json={
                    "harvest_lot_id": lot_id,
                    "buyer_id": buyer_order_partner["id"],
                    "quantity_kg": "10.000",
                },
            )
            assert r_ord.status_code == 201
            block_weather.set()
            assert fut.result(timeout=20.0) == 409

        should_block[0] = False

        # 3. Remaining 40 kg (25 kg standing cap + 15 kg external cap):
        #    Verify stored EN/BN/HI financial explanations across pending -> rejected -> stale -> approved!
        p1 = client.post(f"/api/recovery/{lot_id}/propose", headers=fh).json()
        assert p1["status"] == "awaiting_farmer_approval"
        assert p1["confirmed_revenue_inr"] == "0.00"
        assert p1["projected_standing_net_inr"] == "1180.00"
        assert p1["unconfirmed_external_offer_net_inr"] == "650.00"
        assert "1180.00" in p1["explanation_bn"] and "650.00" in p1["explanation_hi"]

        # Reject p1 -> stored DB explanations updated atomically
        rej = client.post(f"/api/recovery/{p1['id']}/reject", headers=fh).json()
        assert rej["status"] == "rejected_by_farmer"
        assert rej["projected_standing_net_inr"] == "0.00"
        assert "বাতিল করেছেন" in rej["explanation_bn"]

        # Propose p2 -> fresh inspection increments lot.version -> approve p2 fails 409 stale_rejected
        p2 = client.post(f"/api/recovery/{lot_id}/propose", headers=fh).json()
        assert (
            client.post(
                f"/api/harvests/{lot_id}/inspect",
                headers=fh,
                files={"image": ("marigold.jpg", jpeg_bytes, "image/jpeg")},
            ).status_code
            == 200
        )
        r_stale = client.post(f"/api/recovery/{p2['id']}/approve", headers=fh)
        assert r_stale.status_code == 409
        assert r_stale.json()["detail"]["proposal_status"] == "stale_rejected"
        assert "lot_version_mismatch" in r_stale.json()["detail"]["reasons"]

        with pg_session_factory() as db:
            db_p2 = db.get(RecoveryProposal, uuid.UUID(p2["id"]))
            assert db_p2 is not None
            assert db_p2.status == RecoveryProposalStatus.STALE_REJECTED.value
            assert "stale" in (db_p2.explanation_en or "").lower()
            assert "পুরোনো" in (db_p2.explanation_bn or "")

        # Propose p3 -> approve p3 -> confirmed standing 1180.00, external 650.00, TTS text fallback consistent
        p3 = client.post(f"/api/recovery/{lot_id}/propose", headers=fh).json()
        app_res = client.post(f"/api/recovery/{p3['id']}/approve", headers=fh).json()
        assert app_res["proposal"]["status"] == "approved_executed"
        assert app_res["confirmed_revenue_inr"] == "1180.00"
        assert app_res["pending_external_offer_net_inr"] == "650.00"
        assert "1180.00" in app_res["proposal"]["explanation_bn"]
        assert "650.00" in app_res["proposal"]["explanation_hi"]

        tts = client.post(
            "/api/voice/tts", headers=fh, json={"proposal_id": p3["id"], "language": "bn-IN"}
        ).json()
        assert tts["proposal_status"] == "approved_executed"
        assert tts["fallback_to_text"] is True
        assert "1180 টাকা নিশ্চিত হয়েছে" in tts["spoken_text"]
        assert "650 টাকা অপেক্ষমাণ" in tts["spoken_text"]

        with pg_session_factory() as db:
            db_lot = db.get(HarvestLot, uuid.UUID(lot_id))
            assert db_lot is not None
            _assert_lot_conserved_orm(db_lot)
