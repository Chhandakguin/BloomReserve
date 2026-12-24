"""Phase 1.4 tests for atomic order placement, cancellation, recovery proposals,
farmer approval revalidation, rollback, authorization, and multi-connection concurrency
(BR05, BR07, BR10, BR11).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
import tempfile
import threading
import uuid

from fastapi.testclient import TestClient
import pytest
from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Session

from app.auth.tokens import SessionContext, SessionRole
from app.db.base import utcnow
from app.db.locks import for_update_query
from app.db.models import (
    Buyer,
    BuyerType,
    FlowerType,
    HarvestLot,
    Order,
    OrderStatus,
    RecoveryProposal,
    RecoveryProposalStatus,
    Workspace,
    WorkspaceMode,
)
from app.db.session import create_db_engine, create_session_factory, init_db
from app.services.transactions import (
    ConflictOperationError,
    approve_recovery_proposal,
    cancel_order_and_propose_recovery,
    create_buyer_record,
    create_harvest_lot_idempotent,
    place_buyer_order,
    propose_recovery_for_lot,
)


def _future_iso(hours: int = 4) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def _future_dt(hours: int = 4) -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=hours)


def _setup_demo_tokens(client: TestClient) -> tuple[str, dict[str, str], dict[str, str]]:
    """Create an isolated demo workspace and return `(workspace_id, farmer_headers, buyer_headers)`."""
    demo = client.post("/api/sessions/demo", json={"role": "farmer"}).json()
    ws_id = demo["workspace_id"]
    farmer_token = demo["access_token"]
    switched = client.post(
        "/api/sessions/demo/switch-role",
        json={"role": "buyer"},
        headers={"Authorization": f"Bearer {farmer_token}"},
    ).json()
    buyer_token = switched["access_token"]
    client.cookies.clear()
    return (
        ws_id,
        {"Authorization": f"Bearer {farmer_token}"},
        {"Authorization": f"Bearer {buyer_token}"},
    )


def _assert_lot_conserved(lot_json: dict) -> None:
    total = Decimal(str(lot_json["total_kg"]))
    avail = Decimal(str(lot_json["available_kg"]))
    res = Decimal(str(lot_json["reserved_kg"]))
    sold = Decimal(str(lot_json["confirmed_sold_kg"]))
    pend = Decimal(str(lot_json["pending_external_offer_kg"]))
    assert avail >= 0 and res >= 0 and sold >= 0 and pend >= 0
    assert avail + res + sold + pend == total


def test_postgresql_for_update_compilation() -> None:
    """Verify `for_update_query` compiles to `SELECT ... FOR UPDATE` on PostgreSQL."""
    pg_engine = create_db_engine("postgresql+psycopg://u:p@localhost:5432/db")
    try:
        pg_session = Session(bind=pg_engine)
        try:
            stmt = for_update_query(select(HarvestLot), pg_session)
            sql = str(stmt.compile(dialect=postgresql.dialect()))
            assert "FOR UPDATE" in sql
        finally:
            pg_session.close()
    finally:
        pg_engine.dispose()


def test_idempotent_harvest_creation_and_conflict_handling(client: TestClient) -> None:
    _ws_a, farmer_a, _buyer_a = _setup_demo_tokens(client)
    _ws_b, farmer_b, _buyer_b = _setup_demo_tokens(client)

    req_id = str(uuid.uuid4())
    payload = {
        "client_request_id": req_id,
        "flower_type": "marigold",
        "total_kg": "100.000",
        "storage_condition": "ambient",
        "min_acceptable_price_per_kg": "40.00",
        "fallback_net_per_kg": "15.00",
    }

    r1 = client.post("/api/harvests", json=payload, headers=farmer_a)
    assert r1.status_code == 201
    _assert_lot_conserved(r1.json())

    # Exact idempotent replay returns 200 OK with the exact same lot ID
    r2 = client.post("/api/harvests", json=payload, headers=farmer_a)
    assert r2.status_code == 200
    assert r2.json()["id"] == r1.json()["id"]

    # Same client_request_id with different total_kg returns 409 Conflict
    r_conflict = client.post(
        "/api/harvests",
        json={**payload, "total_kg": "80.000"},
        headers=farmer_a,
    )
    assert r_conflict.status_code == 409

    # Same client_request_id from another workspace returns 409 Conflict
    r_cross = client.post("/api/harvests", json=payload, headers=farmer_b)
    assert r_cross.status_code == 409


def test_end_to_end_order_cancel_recovery_approval_and_external_offer_semantics(
    client: TestClient,
) -> None:
    """Full lifecycle: harvest -> order -> cancel -> auto-propose (excluding canceller) ->
    farmer approve (standing confirmed + external pending reply) -> duplicate guards.
    """
    _ws, farmer_hdr, buyer_hdr = _setup_demo_tokens(client)

    lot = client.post(
        "/api/harvests",
        json={
            "client_request_id": str(uuid.uuid4()),
            "flower_type": "marigold",
            "total_kg": "100.000",
            "storage_condition": "ambient",
            "min_acceptable_price_per_kg": "40.00",
            "fallback_net_per_kg": "15.00",
        },
        headers=farmer_hdr,
    ).json()

    # Buyer 1 (initial buyer who will place 100 kg? No: place 40 kg on a 40 kg lot or 60+40!)
    b_canceller = client.post(
        "/api/buyers",
        json={
            "name": "Initial Buyer (Cancels)",
            "buyer_type": "standing_platform",
            "flower_type": "marigold",
            "price_per_kg": "70.00",
            "variable_cost_per_kg": "2.00",
            "fixed_trip_cost": "100.00",
            "max_capacity_kg": "40.000",
            "deadline_at": _future_iso(6),
            "expires_at": _future_iso(3),
            "auto_match_authorized": True,
        },
        headers=buyer_hdr,
    ).json()

    b_keeper = client.post(
        "/api/buyers",
        json={
            "name": "Steady Buyer (60 kg)",
            "buyer_type": "standing_platform",
            "flower_type": "marigold",
            "price_per_kg": "68.00",
            "variable_cost_per_kg": "2.00",
            "fixed_trip_cost": "120.00",
            "max_capacity_kg": "60.000",
            "deadline_at": _future_iso(6),
            "expires_at": _future_iso(3),
            "auto_match_authorized": True,
        },
        headers=buyer_hdr,
    ).json()

    # Alternative recovery buyers: 1 standing (25 kg) + 1 external farmer contact (15 kg)
    b_alt_standing = client.post(
        "/api/buyers",
        json={
            "name": "Recovery Standing Buyer",
            "buyer_type": "standing_platform",
            "flower_type": "marigold",
            "price_per_kg": "62.00",
            "variable_cost_per_kg": "2.00",
            "fixed_trip_cost": "80.00",
            "max_capacity_kg": "25.000",
            "deadline_at": _future_iso(6),
            "expires_at": _future_iso(3),
            "auto_match_authorized": True,
        },
        headers=buyer_hdr,
    ).json()

    b_alt_external = client.post(
        "/api/buyers",
        json={
            "name": "Local Garland Maker (WhatsApp)",
            "buyer_type": "external_farmer_contact",
            "phone": "+919800001234",
            "flower_type": "marigold",
            "price_per_kg": "58.00",
            "variable_cost_per_kg": "1.00",
            "fixed_trip_cost": "40.00",
            "max_capacity_kg": "15.000",
            "deadline_at": _future_iso(6),
            "expires_at": _future_iso(3),
            "auto_match_authorized": False,
        },
        headers=farmer_hdr,
    ).json()

    # Buyer Portal must NOT expose farmer's private external contact!
    buyer_visible = client.get("/api/buyers", headers=buyer_hdr).json()
    assert all(b["buyer_type"] == "standing_platform" for b in buyer_visible)
    farmer_visible = client.get("/api/buyers", headers=farmer_hdr).json()
    assert len(farmer_visible) == 4

    # Place 60 kg + 40 kg orders -> 100 kg sold, 0 kg available
    ord_keep = client.post(
        "/api/orders",
        json={
            "harvest_lot_id": lot["id"],
            "buyer_id": b_keeper["id"],
            "quantity_kg": "60.000",
        },
        headers=buyer_hdr,
    )
    assert ord_keep.status_code == 201

    ord_cancel = client.post(
        "/api/orders",
        json={
            "harvest_lot_id": lot["id"],
            "buyer_id": b_canceller["id"],
            "quantity_kg": "40.000",
        },
        headers=buyer_hdr,
    )
    assert ord_cancel.status_code == 201
    order_to_cancel_id = ord_cancel.json()["id"]

    # Attempting to over-book when available_kg == 0 fails with 409
    overbook = client.post(
        "/api/orders",
        json={
            "harvest_lot_id": lot["id"],
            "buyer_id": b_alt_standing["id"],
            "quantity_kg": "5.000",
        },
        headers=buyer_hdr,
    )
    assert overbook.status_code == 409

    # Cancel the 40 kg order -> restores 40 kg available & auto-generates recovery proposal
    cancel_resp = client.post(
        f"/api/orders/{order_to_cancel_id}/cancel", headers=buyer_hdr
    )
    assert cancel_resp.status_code == 200
    c_data = cancel_resp.json()
    assert c_data["order"]["status"] == "cancelled"
    assert Decimal(c_data["harvest_lot"]["available_kg"]) == Decimal("40.000")
    assert Decimal(c_data["harvest_lot"]["confirmed_sold_kg"]) == Decimal("60.000")
    _assert_lot_conserved(c_data["harvest_lot"])

    # Duplicate cancellation must be rejected with 409 Conflict
    dup_cancel = client.post(
        f"/api/orders/{order_to_cancel_id}/cancel", headers=buyer_hdr
    )
    assert dup_cancel.status_code == 409

    # Role isolation (BR11): Buyer cancelling a platform order MUST NOT receive farmer's
    # private recovery proposal, competitor bids, or external farmer contact details!
    assert c_data["recovery_proposal"] is None
    proposal_id = c_data["recovery_proposal_id"]

    # Farmer fetches the auto-generated recovery proposal
    proposal = client.get(
        f"/api/recovery/{proposal_id}", headers=farmer_hdr
    ).json()
    assert proposal["status"] == "awaiting_farmer_approval"
    assert proposal["trigger_reason"] == "order_cancelled"
    # Before approval, confirmed revenue is strictly 0.00!
    assert Decimal(proposal["confirmed_revenue_inr"]) == Decimal("0.00")
    # Canceller (b_canceller, even though highest price 70/kg!) MUST NOT be re-proposed!
    proposed_buyer_ids = {a["buyer_id"] for a in proposal["allocations_json"]}
    assert b_canceller["id"] not in proposed_buyer_ids
    assert proposed_buyer_ids == {b_alt_standing["id"], b_alt_external["id"]}

    # Farmer approves recovery proposal -> atomic execution!
    approve_resp = client.post(
        f"/api/recovery/{proposal['id']}/approve", headers=farmer_hdr
    )
    assert approve_resp.status_code == 200
    app_data = approve_resp.json()
    assert app_data["proposal"]["status"] == "approved_executed"

    # Standing (25*(62-2)-80 = 1420.00) is confirmed; External (15*(58-1)-40 = 815.00) is pending reply!
    assert Decimal(app_data["confirmed_revenue_inr"]) == Decimal("1420.00")
    assert Decimal(app_data["pending_external_offer_net_inr"]) == Decimal("815.00")

    updated_lot = app_data["harvest_lot"]
    _assert_lot_conserved(updated_lot)
    assert Decimal(updated_lot["available_kg"]) == Decimal("0.000")
    assert Decimal(updated_lot["confirmed_sold_kg"]) == Decimal("85.000")  # 60 + 25
    assert Decimal(updated_lot["pending_external_offer_kg"]) == Decimal("15.000")

    statuses_by_buyer = {o["buyer_id"]: o["status"] for o in app_data["orders"]}
    assert statuses_by_buyer[b_alt_standing["id"]] == "platform_verified_confirmed"
    assert statuses_by_buyer[b_alt_external["id"]] == "offer_pending_reply"

    # Duplicate approval must return 409 AND preserve status == 'approved_executed' (never stale_rejected!)
    dup_approve = client.post(
        f"/api/recovery/{proposal['id']}/approve", headers=farmer_hdr
    )
    assert dup_approve.status_code == 409
    assert dup_approve.json()["detail"]["proposal_status"] == "approved_executed"
    fetched_prop = client.get(
        f"/api/recovery/{proposal['id']}", headers=farmer_hdr
    ).json()
    assert fetched_prop["status"] == "approved_executed"

    # Farmer can withdraw the pending external offer -> restores pending_external_offer_kg to available_kg
    # and receives the full recovery_proposal directly (farmer role)
    ext_order_id = next(
        o["id"] for o in app_data["orders"] if o["buyer_id"] == b_alt_external["id"]
    )
    withdraw_resp = client.post(
        f"/api/orders/{ext_order_id}/cancel", headers=farmer_hdr
    )
    assert withdraw_resp.status_code == 200
    assert withdraw_resp.json()["recovery_proposal"] is not None
    after_withdraw_lot = withdraw_resp.json()["harvest_lot"]
    _assert_lot_conserved(after_withdraw_lot)
    assert Decimal(after_withdraw_lot["pending_external_offer_kg"]) == Decimal("0.000")
    assert Decimal(after_withdraw_lot["available_kg"]) == Decimal("15.000")


@pytest.mark.parametrize(
    "mutation_kind",
    [
        "price_changed",
        "variable_cost_changed",
        "fixed_trip_cost_changed",
        "capacity_reduced",
        "buyer_deactivated",
        "auto_match_revoked",
        "buyer_expired",
        "proposal_expired",
        "concurrent_order_changed_lot_version",
    ],
)
def test_stale_proposal_revalidation_marks_stale_rejected_without_side_effects(
    client: TestClient, db_session: Session, mutation_kind: str
) -> None:
    """Every stale mutation between /propose and /approve must mark proposal `stale_rejected`,
    return 409 Conflict, and leave inventory/capacities/orders completely untouched.
    """
    _ws, farmer_hdr, buyer_hdr = _setup_demo_tokens(client)

    lot = client.post(
        "/api/harvests",
        json={
            "client_request_id": str(uuid.uuid4()),
            "flower_type": "marigold",
            "total_kg": "50.000",
            "storage_condition": "ambient",
            "min_acceptable_price_per_kg": "40.00",
            "fallback_net_per_kg": "15.00",
        },
        headers=farmer_hdr,
    ).json()

    b1 = client.post(
        "/api/buyers",
        json={
            "name": "Target Standing Buyer",
            "buyer_type": "standing_platform",
            "flower_type": "marigold",
            "price_per_kg": "65.00",
            "variable_cost_per_kg": "2.00",
            "fixed_trip_cost": "80.00",
            "max_capacity_kg": "40.000",
            "deadline_at": _future_iso(6),
            "expires_at": _future_iso(3),
            "auto_match_authorized": True,
        },
        headers=buyer_hdr,
    ).json()

    b2 = client.post(
        "/api/buyers",
        json={
            "name": "Other Buyer",
            "buyer_type": "standing_platform",
            "flower_type": "marigold",
            "price_per_kg": "55.00",
            "variable_cost_per_kg": "2.00",
            "fixed_trip_cost": "50.00",
            "max_capacity_kg": "30.000",
            "deadline_at": _future_iso(6),
            "expires_at": _future_iso(3),
            "auto_match_authorized": True,
        },
        headers=buyer_hdr,
    ).json()

    proposal = client.post(
        f"/api/recovery/{lot['id']}/propose", headers=farmer_hdr
    ).json()
    assert proposal["status"] == "awaiting_farmer_approval"

    # Mutate state after proposal snapshot was taken
    if mutation_kind == "price_changed":
        client.patch(
            f"/api/buyers/{b1['id']}",
            json={"price_per_kg": "60.00"},
            headers=buyer_hdr,
        )
    elif mutation_kind == "variable_cost_changed":
        client.patch(
            f"/api/buyers/{b1['id']}",
            json={"variable_cost_per_kg": "5.00"},
            headers=buyer_hdr,
        )
    elif mutation_kind == "fixed_trip_cost_changed":
        client.patch(
            f"/api/buyers/{b1['id']}",
            json={"fixed_trip_cost": "120.00"},
            headers=buyer_hdr,
        )
    elif mutation_kind == "capacity_reduced":
        client.patch(
            f"/api/buyers/{b1['id']}",
            json={"remaining_capacity_kg": "10.000"},
            headers=buyer_hdr,
        )
    elif mutation_kind == "buyer_deactivated":
        client.patch(
            f"/api/buyers/{b1['id']}",
            json={"is_active": False},
            headers=buyer_hdr,
        )
    elif mutation_kind == "auto_match_revoked":
        client.patch(
            f"/api/buyers/{b1['id']}",
            json={"auto_match_authorized": False},
            headers=buyer_hdr,
        )
    elif mutation_kind == "buyer_expired":
        past = datetime.now(timezone.utc) - timedelta(minutes=5)
        orm_b1 = db_session.get(Buyer, uuid.UUID(b1["id"]))
        assert orm_b1 is not None
        orm_b1.expires_at = past
        db_session.commit()
    elif mutation_kind == "proposal_expired":
        past = datetime.now(timezone.utc) - timedelta(minutes=1)
        orm_prop = db_session.get(RecoveryProposal, uuid.UUID(proposal["id"]))
        assert orm_prop is not None
        orm_prop.expires_at = past
        db_session.commit()
    elif mutation_kind == "concurrent_order_changed_lot_version":
        ord_r = client.post(
            "/api/orders",
            json={
                "harvest_lot_id": lot["id"],
                "buyer_id": b2["id"],
                "quantity_kg": "15.000",
            },
            headers=buyer_hdr,
        )
        assert ord_r.status_code == 201

    lot_before = client.get(f"/api/harvests/{lot['id']}", headers=farmer_hdr).json()
    orders_before = client.get("/api/orders", headers=farmer_hdr).json()

    approve_resp = client.post(
        f"/api/recovery/{proposal['id']}/approve", headers=farmer_hdr
    )
    assert approve_resp.status_code == 409
    detail = approve_resp.json()["detail"]
    assert detail["proposal_status"] == "stale_rejected"
    assert len(detail["reasons"]) >= 1

    # Confirm `stale_rejected` was committed while lot & orders were NOT modified by failed approval
    prop_after = client.get(
        f"/api/recovery/{proposal['id']}", headers=farmer_hdr
    ).json()
    assert prop_after["status"] == "stale_rejected"
    lot_after = client.get(f"/api/harvests/{lot['id']}", headers=farmer_hdr).json()
    orders_after = client.get("/api/orders", headers=farmer_hdr).json()
    assert lot_after["available_kg"] == lot_before["available_kg"]
    assert lot_after["version"] == lot_before["version"]
    assert len(orders_after) == len(orders_before)


def test_role_and_cross_workspace_unauthorized_operations_rejected(
    client: TestClient,
) -> None:
    _ws_a, farmer_a, buyer_a = _setup_demo_tokens(client)
    _ws_b, farmer_b, buyer_b = _setup_demo_tokens(client)

    lot_a = client.post(
        "/api/harvests",
        json={
            "client_request_id": str(uuid.uuid4()),
            "flower_type": "marigold",
            "total_kg": "50.000",
            "min_acceptable_price_per_kg": "35.00",
            "fallback_net_per_kg": "10.00",
        },
        headers=farmer_a,
    ).json()

    # Buyer cannot create harvest lots
    assert (
        client.post(
            "/api/harvests",
            json={
                "client_request_id": str(uuid.uuid4()),
                "flower_type": "marigold",
                "total_kg": "20.000",
            },
            headers=buyer_a,
        ).status_code
        == 403
    )

    # Farmer cannot create standing_platform buyers; buyer cannot create external_farmer_contact
    assert (
        client.post(
            "/api/buyers",
            json={
                "name": "Fake Standing",
                "buyer_type": "standing_platform",
                "flower_type": "marigold",
                "price_per_kg": "60.00",
                "max_capacity_kg": "20.000",
                "deadline_at": _future_iso(4),
                "expires_at": _future_iso(2),
                "auto_match_authorized": True,
            },
            headers=farmer_a,
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/api/buyers",
            json={
                "name": "Fake External",
                "buyer_type": "external_farmer_contact",
                "flower_type": "marigold",
                "price_per_kg": "60.00",
                "max_capacity_kg": "20.000",
                "deadline_at": _future_iso(4),
                "expires_at": _future_iso(2),
                "auto_match_authorized": False,
            },
            headers=buyer_a,
        ).status_code
        == 403
    )

    standing_a = client.post(
        "/api/buyers",
        json={
            "name": "Standing A",
            "buyer_type": "standing_platform",
            "flower_type": "marigold",
            "price_per_kg": "60.00",
            "max_capacity_kg": "40.000",
            "deadline_at": _future_iso(4),
            "expires_at": _future_iso(2),
            "auto_match_authorized": True,
        },
        headers=buyer_a,
    ).json()

    # Farmer cannot place buyer orders
    assert (
        client.post(
            "/api/orders",
            json={
                "harvest_lot_id": lot_a["id"],
                "buyer_id": standing_a["id"],
                "quantity_kg": "10.000",
            },
            headers=farmer_a,
        ).status_code
        == 403
    )

    # Buyer in workspace B cannot place order on workspace A's lot
    assert (
        client.post(
            "/api/orders",
            json={
                "harvest_lot_id": lot_a["id"],
                "buyer_id": standing_a["id"],
                "quantity_kg": "10.000",
            },
            headers=buyer_b,
        ).status_code
        == 403
    )

    ord_a = client.post(
        "/api/orders",
        json={
            "harvest_lot_id": lot_a["id"],
            "buyer_id": standing_a["id"],
            "quantity_kg": "10.000",
        },
        headers=buyer_a,
    ).json()

    # Farmer cannot cancel platform_verified_confirmed buyer order; Workspace B buyer cannot cancel either
    assert (
        client.post(f"/api/orders/{ord_a['id']}/cancel", headers=farmer_a).status_code
        == 403
    )
    assert (
        client.post(f"/api/orders/{ord_a['id']}/cancel", headers=buyer_b).status_code
        == 403
    )

    prop_a = client.post(
        f"/api/recovery/{lot_a['id']}/propose", headers=farmer_a
    ).json()

    # Buyer A and Farmer B cannot view, approve, or reject Farmer A's recovery proposal
    for bad_hdr in (buyer_a, farmer_b, buyer_b):
        assert client.get(f"/api/recovery/{prop_a['id']}", headers=bad_hdr).status_code == 403
        assert (
            client.post(
                f"/api/recovery/{prop_a['id']}/approve", headers=bad_hdr
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/recovery/{prop_a['id']}/reject", headers=bad_hdr
            ).status_code
            == 403
        )

    # Farmer A can explicitly reject the proposal -> status becomes rejected_by_farmer, subsequent approve -> 409
    rej = client.post(f"/api/recovery/{prop_a['id']}/reject", headers=farmer_a)
    assert rej.status_code == 200
    assert rej.json()["status"] == "rejected_by_farmer"
    assert (
        client.post(
            f"/api/recovery/{prop_a['id']}/approve", headers=farmer_a
        ).status_code
        == 409
    )


def test_atomic_rollback_on_mid_transaction_failure(db_session: Session) -> None:
    """Simulated crash after flush and before commit rolls back all lot, buyer, order, and proposal mutations."""
    ws = Workspace(mode=WorkspaceMode.DEMO_ISOLATED.value)
    db_session.add(ws)
    db_session.commit()

    now = utcnow()
    farmer_ctx = SessionContext(
        workspace_id=ws.id,
        role=SessionRole.FARMER,
        mode=WorkspaceMode.DEMO_ISOLATED,
        issued_at=now,
        expires_at=now + timedelta(hours=2),
        token_id="t-farmer",
    )
    buyer_ctx = SessionContext(
        workspace_id=ws.id,
        role=SessionRole.BUYER,
        mode=WorkspaceMode.DEMO_ISOLATED,
        issued_at=now,
        expires_at=now + timedelta(hours=2),
        token_id="t-buyer",
    )

    lot, _ = create_harvest_lot_idempotent(
        db_session,
        farmer_ctx,
        client_request_id=uuid.uuid4(),
        flower_type=FlowerType.MARIGOLD,
        total_kg=Decimal("100.000"),
        min_acceptable_price_per_kg=Decimal("35.00"),
        fallback_net_per_kg=Decimal("10.00"),
    )
    buyer = create_buyer_record(
        db_session,
        buyer_ctx,
        name="Rollback Test Buyer",
        buyer_type=BuyerType.STANDING_PLATFORM,
        flower_type=FlowerType.MARIGOLD,
        price_per_kg=Decimal("60.00"),
        variable_cost_per_kg=Decimal("2.00"),
        fixed_trip_cost=Decimal("50.00"),
        max_capacity_kg=Decimal("80.000"),
        remaining_capacity_kg=Decimal("80.000"),
        deadline_at=_future_dt(6),
        expires_at=_future_dt(3),
        auto_match_authorized=True,
    )

    def _boom() -> None:
        raise RuntimeError("simulated mid-transaction failure after flush")

    # 1. Order placement rollback
    with pytest.raises(RuntimeError, match="simulated"):
        place_buyer_order(
            db_session,
            buyer_ctx,
            harvest_lot_id=lot.id,
            buyer_id=buyer.id,
            quantity_kg=Decimal("40.000"),
            before_commit_hook=_boom,
        )

    db_session.expire_all()
    fresh_lot = db_session.get(HarvestLot, lot.id)
    fresh_buyer = db_session.get(Buyer, buyer.id)
    assert fresh_lot is not None and fresh_lot.available_kg == Decimal("100.000")
    assert fresh_lot.version == 1
    assert fresh_buyer is not None and fresh_buyer.remaining_capacity_kg == Decimal("80.000")
    assert fresh_buyer.version == 1
    assert db_session.scalars(select(Order)).all() == []

    # 2. Approval rollback
    proposal, _ = propose_recovery_for_lot(
        db_session, farmer_ctx, harvest_lot_id=lot.id
    )
    assert proposal.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL.value

    with pytest.raises(RuntimeError, match="simulated"):
        approve_recovery_proposal(
            db_session,
            farmer_ctx,
            proposal_id=proposal.id,
            before_commit_hook=_boom,
        )

    db_session.expire_all()
    fresh_prop = db_session.get(RecoveryProposal, proposal.id)
    fresh_lot = db_session.get(HarvestLot, lot.id)
    fresh_buyer = db_session.get(Buyer, buyer.id)
    assert (
        fresh_prop is not None
        and fresh_prop.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL.value
    )
    assert fresh_lot is not None and fresh_lot.available_kg == Decimal("100.000")
    assert fresh_buyer is not None and fresh_buyer.remaining_capacity_kg == Decimal("80.000")
    assert db_session.scalars(select(Order)).all() == []

    # 3. Cancellation rollback
    real_order, _, _ = place_buyer_order(
        db_session,
        buyer_ctx,
        harvest_lot_id=lot.id,
        buyer_id=buyer.id,
        quantity_kg=Decimal("30.000"),
    )
    with pytest.raises(RuntimeError, match="simulated"):
        cancel_order_and_propose_recovery(
            db_session,
            buyer_ctx,
            order_id=real_order.id,
            before_commit_hook=_boom,
        )

    db_session.expire_all()
    fresh_order = db_session.get(Order, real_order.id)
    fresh_lot = db_session.get(HarvestLot, lot.id)
    assert (
        fresh_order is not None
        and fresh_order.status == OrderStatus.PLATFORM_VERIFIED_CONFIRMED.value
    )
    assert fresh_lot is not None and fresh_lot.confirmed_sold_kg == Decimal("30.000")


def test_concurrent_independent_connections_prevent_double_booking_duplicate_approvals_and_races() -> None:
    """Stress concurrent threads using independent DB connections against a file-based SQLite WAL DB:
    1) 6 concurrent 60 kg order placements on a 100 kg lot -> exactly 1 succeeds, 5 conflict (409).
    2) 5 concurrent cancellations of that 60 kg order -> exactly 1 succeeds, 4 conflict (409).
    3) 6 concurrent approvals of the resulting recovery proposal -> exactly 1 succeeds, 5 conflict (409).
    4) Direct race: concurrent buyer order (70 kg) vs farmer recovery approval (60 kg) on a 100 kg lot ->
       exactly 1 wins, loser conflicts cleanly, inventory conserved!
    """
    cache_dir = Path(".pytest_cache")
    cache_dir.mkdir(exist_ok=True)

    with tempfile.TemporaryDirectory(dir=cache_dir) as temp_dir:
        db_path = Path(temp_dir) / "concurrency_phase1_4.db"
        engine = create_db_engine(
            f"sqlite:///{db_path.as_posix()}",
        )
        init_db(engine)
        session_factory = create_session_factory(engine)

        try:
            now = utcnow()
            with session_factory() as seed_db:
                ws = Workspace(mode=WorkspaceMode.DEMO_ISOLATED.value)
                seed_db.add(ws)
                seed_db.commit()
                ws_id = ws.id

            farmer_ctx = SessionContext(
                workspace_id=ws_id,
                role=SessionRole.FARMER,
                mode=WorkspaceMode.DEMO_ISOLATED,
                issued_at=now,
                expires_at=now + timedelta(hours=2),
                token_id="conc-farmer",
            )
            buyer_ctx = SessionContext(
                workspace_id=ws_id,
                role=SessionRole.BUYER,
                mode=WorkspaceMode.DEMO_ISOLATED,
                issued_at=now,
                expires_at=now + timedelta(hours=2),
                token_id="conc-buyer",
            )

            with session_factory() as seed_db:
                lot, _ = create_harvest_lot_idempotent(
                    seed_db,
                    farmer_ctx,
                    client_request_id=uuid.uuid4(),
                    flower_type=FlowerType.MARIGOLD,
                    total_kg=Decimal("100.000"),
                    min_acceptable_price_per_kg=Decimal("35.00"),
                    fallback_net_per_kg=Decimal("10.00"),
                )
                lot_id = lot.id

                buyers_ids: list[uuid.UUID] = []
                for idx in range(6):
                    b = create_buyer_record(
                        seed_db,
                        buyer_ctx,
                        name=f"ConcurrentBuyer-{idx}",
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
                    buyers_ids.append(b.id)

            # --- Subtest 1: 6 concurrent 60 kg orders on a 100 kg lot ---
            barrier_orders = threading.Barrier(6)

            def _place_worker(b_id: uuid.UUID) -> str:
                with session_factory() as worker_db:
                    barrier_orders.wait()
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
                order_outcomes = list(pool.map(_place_worker, buyers_ids))

            oks = [x for x in order_outcomes if x.startswith("ok:")]
            conflicts = [x for x in order_outcomes if x == "conflict"]
            assert len(oks) == 1, f"Expected 1 winner, got {order_outcomes}"
            assert len(conflicts) == 5
            winning_order_id = uuid.UUID(oks[0].split(":", 1)[1])

            with session_factory() as check_db:
                lot_chk = check_db.get(HarvestLot, lot_id)
                assert lot_chk is not None
                assert lot_chk.available_kg == Decimal("40.000")
                assert lot_chk.confirmed_sold_kg == Decimal("60.000")

            # --- Subtest 2: 5 concurrent cancellations of that 60 kg order ---
            barrier_cancel = threading.Barrier(5)

            def _cancel_worker(_i: int) -> str:
                with session_factory() as worker_db:
                    barrier_cancel.wait()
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
            cancel_conflicts = [x for x in cancel_outcomes if x == "conflict"]
            assert len(cancel_oks) == 1, f"Expected 1 cancel winner, got {cancel_outcomes}"
            assert len(cancel_conflicts) == 4
            generated_proposal_id = uuid.UUID(cancel_oks[0].split(":", 1)[1])

            with session_factory() as check_db:
                lot_chk = check_db.get(HarvestLot, lot_id)
                assert lot_chk is not None
                assert lot_chk.available_kg == Decimal("100.000")
                assert lot_chk.confirmed_sold_kg == Decimal("0.000")

            # --- Subtest 3: 6 concurrent approvals of the same recovery proposal ---
            barrier_approve = threading.Barrier(6)

            def _approve_worker(_i: int) -> str:
                with session_factory() as worker_db:
                    barrier_approve.wait()
                    try:
                        res = approve_recovery_proposal(
                            worker_db,
                            farmer_ctx,
                            proposal_id=generated_proposal_id,
                        )
                        return f"ok:{len(res.orders)}"
                    except ConflictOperationError:
                        return "conflict"

            with ThreadPoolExecutor(max_workers=6) as pool:
                approve_outcomes = list(pool.map(_approve_worker, range(6)))

            approve_oks = [x for x in approve_outcomes if x.startswith("ok:")]
            approve_conflicts = [x for x in approve_outcomes if x == "conflict"]
            assert len(approve_oks) == 1, f"Expected 1 approval winner, got {approve_outcomes}"
            assert len(approve_conflicts) == 5

            with session_factory() as check_db:
                lot_chk = check_db.get(HarvestLot, lot_id)
                prop_chk = check_db.get(RecoveryProposal, generated_proposal_id)
                assert prop_chk is not None
                assert prop_chk.status == RecoveryProposalStatus.APPROVED_EXECUTED.value
                assert lot_chk is not None
                assert lot_chk.available_kg == Decimal("0.000")
                assert lot_chk.confirmed_sold_kg == Decimal("100.000")

            # --- Subtest 4: Direct Buyer Order (70 kg) vs Farmer Approval (60 kg) race on fresh 100 kg lot ---
            with session_factory() as seed_db:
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
                b_auto = create_buyer_record(
                    seed_db,
                    buyer_ctx,
                    name="Rose Auto-Match Buyer (60 kg)",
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
                    name="Rose Portal Direct Buyer (70 kg)",
                    buyer_type=BuyerType.STANDING_PLATFORM,
                    flower_type=FlowerType.ROSE,
                    price_per_kg=Decimal("70.00"),
                    variable_cost_per_kg=Decimal("2.00"),
                    fixed_trip_cost=Decimal("50.00"),
                    max_capacity_kg=Decimal("70.000"),
                    remaining_capacity_kg=Decimal("70.000"),
                    deadline_at=_future_dt(6),
                    expires_at=_future_dt(3),
                    auto_match_authorized=False,  # not in auto-proposal, places manual order
                )
                b_portal_id = b_portal.id
                prop2, _ = propose_recovery_for_lot(
                    seed_db, farmer_ctx, harvest_lot_id=lot2_id
                )
                prop2_id = prop2.id
                assert prop2.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL.value
                assert b_auto.id is not None

            barrier_race = threading.Barrier(2)

            def _race_order() -> str:
                with session_factory() as worker_db:
                    barrier_race.wait()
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
                with session_factory() as worker_db:
                    barrier_race.wait()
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
                f_ord = pool.submit(_race_order)
                f_app = pool.submit(_race_approve)
                race_results = {f_ord.result(), f_app.result()}

            assert race_results in [
                {"order_won", "approve_conflict"},
                {"approve_won", "order_conflict"},
            ], f"Unexpected race outcome: {race_results}"

            with session_factory() as check_db:
                lot2_chk = check_db.get(HarvestLot, lot2_id)
                prop2_chk = check_db.get(RecoveryProposal, prop2_id)
                assert lot2_chk is not None and prop2_chk is not None
                assert (
                    lot2_chk.available_kg
                    + lot2_chk.reserved_kg
                    + lot2_chk.confirmed_sold_kg
                    + lot2_chk.pending_external_offer_kg
                    == Decimal("100.000")
                )
                if "order_won" in race_results:
                    assert lot2_chk.confirmed_sold_kg == Decimal("70.000")
                    assert prop2_chk.status == RecoveryProposalStatus.STALE_REJECTED.value
                else:
                    assert lot2_chk.confirmed_sold_kg == Decimal("60.000")
                    assert prop2_chk.status == RecoveryProposalStatus.APPROVED_EXECUTED.value

            # --- Subtest 5: Concurrent Buyer-Capacity Race (5 x 30 kg on 40 kg buyer, 200 kg lot) ---
            with session_factory() as seed_db:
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
                    name="Limited Capacity Buyer (40 kg)",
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

            barrier_cap = threading.Barrier(5)

            def _cap_worker(_i: int) -> str:
                with session_factory() as worker_db:
                    barrier_cap.wait()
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

            with session_factory() as check_db:
                b_chk = check_db.get(Buyer, cap_buyer_id)
                l_chk = check_db.get(HarvestLot, big_lot_id)
                assert b_chk is not None and b_chk.remaining_capacity_kg == Decimal("10.000")
                assert l_chk is not None and l_chk.confirmed_sold_kg == Decimal("30.000")
        finally:
            engine.dispose()


def test_concurrent_http_requests_with_auth_and_independent_connections(
    test_settings,
) -> None:
    """End-to-end HTTP concurrency test exercising `get_current_session` + `BEGIN IMMEDIATE`."""
    from app.main import create_app

    cache_dir = Path(".pytest_cache")
    cache_dir.mkdir(exist_ok=True)

    with tempfile.TemporaryDirectory(dir=cache_dir) as temp_dir:
        db_path = Path(temp_dir) / "http_concurrency_phase1_4.db"
        engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")
        init_db(engine)
        app = create_app(engine=engine, settings=test_settings)

        try:
            with TestClient(app) as setup_client:
                _ws, farmer_hdr, buyer_hdr = _setup_demo_tokens(setup_client)
                lot = setup_client.post(
                    "/api/harvests",
                    json={
                        "client_request_id": str(uuid.uuid4()),
                        "flower_type": "jasmine",
                        "total_kg": "50.000",
                        "min_acceptable_price_per_kg": "40.00",
                        "fallback_net_per_kg": "10.00",
                    },
                    headers=farmer_hdr,
                ).json()
                buyer = setup_client.post(
                    "/api/buyers",
                    json={
                        "name": "HTTP Concurrent Jasmine Buyer",
                        "buyer_type": "standing_platform",
                        "flower_type": "jasmine",
                        "price_per_kg": "90.00",
                        "variable_cost_per_kg": "2.00",
                        "fixed_trip_cost": "40.00",
                        "max_capacity_kg": "50.000",
                        "deadline_at": _future_iso(6),
                        "expires_at": _future_iso(3),
                        "auto_match_authorized": True,
                    },
                    headers=buyer_hdr,
                ).json()
                proposal = setup_client.post(
                    f"/api/recovery/{lot['id']}/propose", headers=farmer_hdr
                ).json()

            barrier = threading.Barrier(4)

            def _http_approve(_i: int) -> int:
                with TestClient(app) as worker_client:
                    barrier.wait()
                    r = worker_client.post(
                        f"/api/recovery/{proposal['id']}/approve",
                        headers=farmer_hdr,
                    )
                    return r.status_code

            with ThreadPoolExecutor(max_workers=4) as pool:
                codes = list(pool.map(_http_approve, range(4)))

            assert sorted(codes) == [200, 409, 409, 409], f"Got status codes: {codes}"

            with TestClient(app) as check_client:
                final_lot = check_client.get(
                    f"/api/harvests/{lot['id']}", headers=farmer_hdr
                ).json()
                _assert_lot_conserved(final_lot)
                assert Decimal(final_lot["confirmed_sold_kg"]) == Decimal("50.000")
                assert buyer["id"] is not None
        finally:
            engine.dispose()


def test_exceeding_15_eligible_buyers_returns_422_on_propose_and_does_not_abort_cancel(
    client: TestClient,
) -> None:
    """More than 15 eligible active buyers returns 422 on /propose and never blocks order cancellation."""
    _ws, farmer_hdr, buyer_hdr = _setup_demo_tokens(client)

    lot = client.post(
        "/api/harvests",
        json={
            "client_request_id": str(uuid.uuid4()),
            "flower_type": "marigold",
            "total_kg": "100.000",
            "min_acceptable_price_per_kg": "35.00",
            "fallback_net_per_kg": "10.00",
        },
        headers=farmer_hdr,
    ).json()

    buyer_ids: list[str] = []
    for i in range(17):
        b = client.post(
            "/api/buyers",
            json={
                "name": f"CapBuyer-{i}",
                "buyer_type": "standing_platform",
                "flower_type": "marigold",
                "price_per_kg": "65.00",
                "variable_cost_per_kg": "2.00",
                "fixed_trip_cost": "50.00",
                "max_capacity_kg": "30.000",
                "deadline_at": _future_iso(6),
                "expires_at": _future_iso(3),
                "auto_match_authorized": True,
            },
            headers=buyer_hdr,
        ).json()
        buyer_ids.append(b["id"])

    # Direct /propose returns clean 422 (never 500)
    prop_resp = client.post(f"/api/recovery/{lot['id']}/propose", headers=farmer_hdr)
    assert prop_resp.status_code == 422

    # Order placement + cancellation still succeeds atomically even with 16 remaining eligible buyers
    ord_resp = client.post(
        "/api/orders",
        json={
            "harvest_lot_id": lot["id"],
            "buyer_id": buyer_ids[0],
            "quantity_kg": "20.000",
        },
        headers=buyer_hdr,
    )
    assert ord_resp.status_code == 201

    cancel_resp = client.post(
        f"/api/orders/{ord_resp.json()['id']}/cancel", headers=buyer_hdr
    )
    assert cancel_resp.status_code == 200
    assert cancel_resp.json()["order"]["status"] == "cancelled"
    assert Decimal(cancel_resp.json()["harvest_lot"]["available_kg"]) == Decimal("100.000")
    assert cancel_resp.json()["recovery_proposal"] is None

    # Farmer sees the honest `no_feasible_recovery` proposal noting the solver cap
    prop = client.get(
        f"/api/recovery/{cancel_resp.json()['recovery_proposal_id']}",
        headers=farmer_hdr,
    ).json()
    assert prop["status"] == "no_feasible_recovery"
    assert "exceeded exact solver limit" in (prop["explanation_en"] or "")


def test_concurrent_idempotent_harvest_and_approve_vs_reject_races() -> None:
    """Adversarial concurrency:
    1) 6 concurrent identical `client_request_id` harvest creates -> 1 created, 5 replays, 1 unique lot.
    2) Simultaneous farmer approve vs reject on same proposal -> exactly 1 wins, loser conflicts cleanly.
    """
    from app.services.transactions import reject_recovery_proposal

    cache_dir = Path(".pytest_cache")
    cache_dir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache_dir) as temp_dir:
        db_path = Path(temp_dir) / "adv_races_phase1_4.db"
        engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")
        init_db(engine)
        sf = create_session_factory(engine)
        try:
            now = utcnow()
            with sf() as db:
                ws = Workspace(mode=WorkspaceMode.DEMO_ISOLATED.value)
                db.add(ws)
                db.commit()
                ws_id = ws.id

            f_ctx = SessionContext(
                workspace_id=ws_id,
                role=SessionRole.FARMER,
                mode=WorkspaceMode.DEMO_ISOLATED,
                issued_at=now,
                expires_at=now + timedelta(hours=2),
                token_id="adv-f",
            )
            b_ctx = SessionContext(
                workspace_id=ws_id,
                role=SessionRole.BUYER,
                mode=WorkspaceMode.DEMO_ISOLATED,
                issued_at=now,
                expires_at=now + timedelta(hours=2),
                token_id="adv-b",
            )

            req_id = uuid.uuid4()
            bar1 = threading.Barrier(6)

            def _harvest_worker(_i: int) -> tuple[uuid.UUID, bool]:
                with sf() as db:
                    bar1.wait()
                    lot, created = create_harvest_lot_idempotent(
                        db,
                        f_ctx,
                        client_request_id=req_id,
                        flower_type=FlowerType.MARIGOLD,
                        total_kg=Decimal("80.000"),
                        min_acceptable_price_per_kg=Decimal("40.00"),
                        fallback_net_per_kg=Decimal("10.00"),
                    )
                    return lot.id, created

            with ThreadPoolExecutor(max_workers=6) as pool:
                h_results = list(pool.map(_harvest_worker, range(6)))

            unique_ids = {r[0] for r in h_results}
            assert len(unique_ids) == 1
            assert sum(1 for r in h_results if r[1]) == 1
            lot_id = next(iter(unique_ids))

            with sf() as db:
                create_buyer_record(
                    db,
                    b_ctx,
                    name="ApproveRejectBuyer",
                    buyer_type=BuyerType.STANDING_PLATFORM,
                    flower_type=FlowerType.MARIGOLD,
                    price_per_kg=Decimal("65.00"),
                    variable_cost_per_kg=Decimal("2.00"),
                    fixed_trip_cost=Decimal("50.00"),
                    max_capacity_kg=Decimal("80.000"),
                    remaining_capacity_kg=Decimal("80.000"),
                    deadline_at=_future_dt(6),
                    expires_at=_future_dt(3),
                    auto_match_authorized=True,
                )
                prop, _ = propose_recovery_for_lot(db, f_ctx, harvest_lot_id=lot_id)
                prop_id = prop.id

            bar2 = threading.Barrier(2)

            def _w_approve() -> str:
                with sf() as db:
                    bar2.wait()
                    try:
                        approve_recovery_proposal(db, f_ctx, proposal_id=prop_id)
                        return "approve_ok"
                    except ConflictOperationError:
                        return "approve_conflict"

            def _w_reject() -> str:
                with sf() as db:
                    bar2.wait()
                    try:
                        reject_recovery_proposal(db, f_ctx, proposal_id=prop_id)
                        return "reject_ok"
                    except ConflictOperationError:
                        return "reject_conflict"

            with ThreadPoolExecutor(max_workers=2) as pool:
                f1 = pool.submit(_w_approve)
                f2 = pool.submit(_w_reject)
                outcomes = {f1.result(), f2.result()}

            assert outcomes in [
                {"approve_ok", "reject_conflict"},
                {"reject_ok", "approve_conflict"},
            ], f"Unexpected approve/reject outcomes: {outcomes}"

            with sf() as db:
                p_chk = db.get(RecoveryProposal, prop_id)
                l_chk = db.get(HarvestLot, lot_id)
                assert p_chk is not None and l_chk is not None
                assert l_chk.available_kg + l_chk.confirmed_sold_kg == Decimal("80.000")
                if "approve_ok" in outcomes:
                    assert p_chk.status == RecoveryProposalStatus.APPROVED_EXECUTED.value
                    assert l_chk.confirmed_sold_kg == Decimal("80.000")
                else:
                    assert p_chk.status == RecoveryProposalStatus.REJECTED_BY_FARMER.value
                    assert l_chk.confirmed_sold_kg == Decimal("0.000")
        finally:
            engine.dispose()


def test_buyer_facing_responses_redact_private_farmer_pricing(
    client: TestClient,
) -> None:
    """Regression (Defect 1): Buyer-role GET /api/harvests, GET /api/harvests/{id},
    and POST /api/orders/{id}/cancel must omit `min_acceptable_price_per_kg` and
    `fallback_net_per_kg`, while farmer-role responses still include them.
    """
    _ws, farmer_hdr, buyer_hdr = _setup_demo_tokens(client)

    lot = client.post(
        "/api/harvests",
        json={
            "client_request_id": str(uuid.uuid4()),
            "flower_type": "marigold",
            "total_kg": "50.000",
            "storage_condition": "ambient",
            "min_acceptable_price_per_kg": "40.00",
            "fallback_net_per_kg": "15.00",
        },
        headers=farmer_hdr,
    ).json()
    assert lot["min_acceptable_price_per_kg"] == "40.00"
    assert lot["fallback_net_per_kg"] == "15.00"

    # 1. GET /api/harvests (list)
    buyer_list = client.get("/api/harvests", headers=buyer_hdr)
    assert buyer_list.status_code == 200
    assert len(buyer_list.json()) == 1
    assert "min_acceptable_price_per_kg" not in buyer_list.json()[0]
    assert "fallback_net_per_kg" not in buyer_list.json()[0]

    farmer_list = client.get("/api/harvests", headers=farmer_hdr)
    assert farmer_list.status_code == 200
    assert farmer_list.json()[0]["min_acceptable_price_per_kg"] == "40.00"
    assert farmer_list.json()[0]["fallback_net_per_kg"] == "15.00"

    # 2. GET /api/harvests/{lot_id}
    buyer_detail = client.get(f"/api/harvests/{lot['id']}", headers=buyer_hdr)
    assert buyer_detail.status_code == 200
    assert "min_acceptable_price_per_kg" not in buyer_detail.json()
    assert "fallback_net_per_kg" not in buyer_detail.json()

    farmer_detail = client.get(f"/api/harvests/{lot['id']}", headers=farmer_hdr)
    assert farmer_detail.status_code == 200
    assert farmer_detail.json()["min_acceptable_price_per_kg"] == "40.00"
    assert farmer_detail.json()["fallback_net_per_kg"] == "15.00"

    # 3. POST /api/orders/{id}/cancel
    buyer = client.post(
        "/api/buyers",
        json={
            "name": "Buyer Redaction Test",
            "buyer_type": "standing_platform",
            "flower_type": "marigold",
            "price_per_kg": "65.00",
            "variable_cost_per_kg": "2.00",
            "fixed_trip_cost": "50.00",
            "max_capacity_kg": "30.000",
            "deadline_at": _future_iso(6),
            "expires_at": _future_iso(3),
            "auto_match_authorized": True,
        },
        headers=buyer_hdr,
    ).json()
    order = client.post(
        "/api/orders",
        json={
            "harvest_lot_id": lot["id"],
            "buyer_id": buyer["id"],
            "quantity_kg": "20.000",
        },
        headers=buyer_hdr,
    ).json()

    cancel_resp = client.post(
        f"/api/orders/{order['id']}/cancel", headers=buyer_hdr
    )
    assert cancel_resp.status_code == 200
    cancel_lot = cancel_resp.json()["harvest_lot"]
    assert "min_acceptable_price_per_kg" not in cancel_lot
    assert "fallback_net_per_kg" not in cancel_lot
    assert cancel_resp.json()["recovery_proposal"] is None


def test_harvest_replay_rejects_changed_district_coords_and_harvested_at(
    client: TestClient,
) -> None:
    """Regression (Defect 5): Reusing `client_request_id` with changed `district`,
    `lat`, `lng`, or explicit `harvested_at` must return 409 Conflict.
    """
    _ws, farmer_hdr, _buyer_hdr = _setup_demo_tokens(client)

    req_id = str(uuid.uuid4())
    t1 = datetime(2026, 12, 24, 6, 30, 0, tzinfo=timezone.utc).isoformat()
    t2 = datetime(2026, 12, 24, 7, 30, 0, tzinfo=timezone.utc).isoformat()
    base_payload = {
        "client_request_id": req_id,
        "flower_type": "marigold",
        "total_kg": "50.000",
        "storage_condition": "ambient",
        "harvested_at": t1,
        "district": "Purba Medinipur",
        "lat": 22.4,
        "lng": 87.74,
        "min_acceptable_price_per_kg": "40.00",
        "fallback_net_per_kg": "15.00",
    }

    r1 = client.post("/api/harvests", json=base_payload, headers=farmer_hdr)
    assert r1.status_code == 201

    # Exact replay (including same district/lat/lng/harvested_at) returns 200
    r_same = client.post("/api/harvests", json=base_payload, headers=farmer_hdr)
    assert r_same.status_code == 200
    assert r_same.json()["id"] == r1.json()["id"]

    # Replay omitting optional harvested_at when all other fields match returns 200
    no_ts_payload = {k: v for k, v in base_payload.items() if k != "harvested_at"}
    r_no_ts = client.post("/api/harvests", json=no_ts_payload, headers=farmer_hdr)
    assert r_no_ts.status_code == 200

    # Any changed client-supplied field MUST return 409 Conflict
    for override in (
        {"district": "Howrah"},
        {"district": None},
        {"lat": 22.58},
        {"lat": None},
        {"lng": 88.31},
        {"lng": None},
        {"harvested_at": t2},
    ):
        resp = client.post(
            "/api/harvests",
            json={**base_payload, **override},
            headers=farmer_hdr,
        )
        assert resp.status_code == 409, f"Expected 409 for override {override}, got {resp.status_code}"


@pytest.mark.parametrize(
    "null_field",
    [
        "price_per_kg",
        "variable_cost_per_kg",
        "fixed_trip_cost",
        "remaining_capacity_kg",
        "deadline_at",
        "expires_at",
        "auto_match_authorized",
        "is_active",
    ],
)
def test_buyer_patch_rejects_explicit_null_with_422(
    client: TestClient, null_field: str
) -> None:
    """Regression (Defect 6): Explicit null for any non-nullable Buyer PATCH field
    must return 422 (never 500), while omitted fields continue to succeed.
    """
    _ws, _farmer_hdr, buyer_hdr = _setup_demo_tokens(client)

    buyer = client.post(
        "/api/buyers",
        json={
            "name": "Null Patch Guard Buyer",
            "buyer_type": "standing_platform",
            "flower_type": "marigold",
            "price_per_kg": "65.00",
            "variable_cost_per_kg": "2.00",
            "fixed_trip_cost": "50.00",
            "max_capacity_kg": "40.000",
            "deadline_at": _future_iso(6),
            "expires_at": _future_iso(3),
            "auto_match_authorized": True,
        },
        headers=buyer_hdr,
    ).json()

    resp = client.patch(
        f"/api/buyers/{buyer['id']}",
        json={null_field: None},
        headers=buyer_hdr,
    )
    assert resp.status_code == 422

    # Valid partial PATCH with omitted fields still returns 200
    ok_resp = client.patch(
        f"/api/buyers/{buyer['id']}",
        json={"price_per_kg": "64.00"},
        headers=buyer_hdr,
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["price_per_kg"] == "64.00"


def test_expiry_is_revalidated_after_waiting_for_write_lock() -> None:
    """Regression (Defect 2): Requests entering before expiry that wait on a write lock
    until after expiry must reject expired buyer demand / expired proposals using post-lock time.
    """
    import time
    from app.db.locks import atomic_write_transaction

    cache_dir = Path(".pytest_cache")
    cache_dir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache_dir) as temp_dir:
        db_path = Path(temp_dir) / "lock_expiry_phase1_5.db"
        engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")
        init_db(engine)
        sf = create_session_factory(engine)
        try:
            now = utcnow()
            with sf() as db:
                ws = Workspace(mode=WorkspaceMode.DEMO_ISOLATED.value)
                db.add(ws)
                db.commit()
                ws_id = ws.id

            f_ctx = SessionContext(
                workspace_id=ws_id,
                role=SessionRole.FARMER,
                mode=WorkspaceMode.DEMO_ISOLATED,
                issued_at=now,
                expires_at=now + timedelta(hours=2),
                token_id="exp-f",
            )
            b_ctx = SessionContext(
                workspace_id=ws_id,
                role=SessionRole.BUYER,
                mode=WorkspaceMode.DEMO_ISOLATED,
                issued_at=now,
                expires_at=now + timedelta(hours=2),
                token_id="exp-b",
            )

            # Part A: Order placement waits for write lock past buyer.expires_at
            with sf() as db:
                lot, _ = create_harvest_lot_idempotent(
                    db,
                    f_ctx,
                    client_request_id=uuid.uuid4(),
                    flower_type=FlowerType.MARIGOLD,
                    total_kg=Decimal("50.000"),
                    min_acceptable_price_per_kg=Decimal("35.00"),
                    fallback_net_per_kg=Decimal("10.00"),
                )
                exp_soon = utcnow() + timedelta(milliseconds=250)
                buyer = create_buyer_record(
                    db,
                    b_ctx,
                    name="Expiring Lock-Wait Buyer",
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
                lot_id, buyer_id = lot.id, buyer.id

            lock_acquired = threading.Event()
            order_started = threading.Event()

            def _hold_write_lock() -> None:
                with sf() as holder_db:
                    with atomic_write_transaction(holder_db):
                        lock_acquired.set()
                        order_started.wait(timeout=2.0)
                        # Hold lock past exp_soon (250ms -> sleep 400ms)
                        time.sleep(0.40)

            def _try_order_before_expiry() -> list[str]:
                lock_acquired.wait(timeout=2.0)
                # Confirm we enter place_buyer_order BEFORE exp_soon
                assert utcnow() < exp_soon
                order_started.set()
                with sf() as worker_db:
                    try:
                        place_buyer_order(
                            worker_db,
                            b_ctx,
                            harvest_lot_id=lot_id,
                            buyer_id=buyer_id,
                            quantity_kg=Decimal("20.000"),
                        )
                        return ["unexpected_success"]
                    except ConflictOperationError as exc:
                        return exc.reasons

            with ThreadPoolExecutor(max_workers=2) as pool:
                f_hold = pool.submit(_hold_write_lock)
                f_ord = pool.submit(_try_order_before_expiry)
                f_hold.result()
                order_reasons = f_ord.result()

            assert "buyer_demand_expired" in order_reasons

            # Part B: Proposal approval waits for write lock past proposal.expires_at
            with sf() as db:
                b2 = create_buyer_record(
                    db,
                    b_ctx,
                    name="Long-lived Buyer For Expiring Proposal",
                    buyer_type=BuyerType.STANDING_PLATFORM,
                    flower_type=FlowerType.MARIGOLD,
                    price_per_kg=Decimal("65.00"),
                    variable_cost_per_kg=Decimal("2.00"),
                    fixed_trip_cost=Decimal("40.00"),
                    max_capacity_kg=Decimal("30.000"),
                    remaining_capacity_kg=Decimal("30.000"),
                    deadline_at=_future_dt(4),
                    expires_at=_future_dt(2),
                    auto_match_authorized=True,
                )
                prop, _ = propose_recovery_for_lot(db, f_ctx, harvest_lot_id=lot_id)
                prop_exp_soon = utcnow() + timedelta(milliseconds=250)
                orm_prop = db.get(RecoveryProposal, prop.id)
                assert orm_prop is not None and b2.id is not None
                orm_prop.expires_at = prop_exp_soon
                db.commit()
                prop_id = prop.id

            lock_acquired2 = threading.Event()
            approve_started = threading.Event()

            def _hold_write_lock_2() -> None:
                with sf() as holder_db:
                    with atomic_write_transaction(holder_db):
                        lock_acquired2.set()
                        approve_started.wait(timeout=2.0)
                        time.sleep(0.40)

            def _try_approve_before_expiry() -> tuple[str | None, list[str]]:
                lock_acquired2.wait(timeout=2.0)
                assert utcnow() < prop_exp_soon
                approve_started.set()
                with sf() as worker_db:
                    try:
                        approve_recovery_proposal(
                            worker_db,
                            f_ctx,
                            proposal_id=prop_id,
                        )
                        return ("unexpected_success", [])
                    except ConflictOperationError as exc:
                        return (exc.proposal_status, exc.reasons)

            with ThreadPoolExecutor(max_workers=2) as pool:
                f_hold2 = pool.submit(_hold_write_lock_2)
                f_app = pool.submit(_try_approve_before_expiry)
                f_hold2.result()
                prop_status, prop_reasons = f_app.result()

            assert prop_status == RecoveryProposalStatus.STALE_REJECTED.value
            assert "proposal_expired" in prop_reasons
        finally:
            engine.dispose()


def test_file_sqlite_wal_authenticated_get_harvests_during_uncommitted_same_table_update(
    test_settings,
) -> None:
    """Regression: Authenticated `GET /api/harvests` during an uncommitted same-table
    update on temporary file-based SQLite with WAL must succeed with true WAL snapshot
    isolation (no HTTP 500, no deadlocks, no dirty reads, no lost writes) across commit,
    rollback/exception, and mixed concurrent reader/writer load.
    """
    from app.db.locks import atomic_write_transaction
    from app.main import create_app

    cache_dir = Path(".pytest_cache")
    cache_dir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache_dir) as temp_dir:
        db_file = Path(temp_dir) / "wal_reader_writer.db"
        engine = create_db_engine(f"sqlite:///{db_file.as_posix()}")
        init_db(engine)
        sf = create_session_factory(engine)
        app = create_app(engine=engine, settings=test_settings)

        try:
            with TestClient(app) as setup_client:
                _ws, farmer_hdr, buyer_hdr = _setup_demo_tokens(setup_client)
                lot = setup_client.post(
                    "/api/harvests",
                    json={
                        "client_request_id": str(uuid.uuid4()),
                        "flower_type": "marigold",
                        "total_kg": "50.000",
                        "district": "Purba Medinipur",
                        "min_acceptable_price_per_kg": "40.00",
                        "fallback_net_per_kg": "15.00",
                    },
                    headers=farmer_hdr,
                ).json()
                lot_id = uuid.UUID(lot["id"])

            # Case 1: Uncommitted UPDATE on harvest_lots while authenticated GET /api/harvests runs.
            # Under SQLite WAL, reader runs concurrently WITHOUT blocking or HTTP 500, sees the
            # pre-commit snapshot ("Purba Medinipur"), and post-commit sees "Howrah" (no lost write).
            write_flushed = threading.Event()
            reader_done = threading.Event()

            def _uncommitted_update_then_commit() -> None:
                with sf() as writer_db:
                    with atomic_write_transaction(writer_db):
                        orm_lot = writer_db.get(HarvestLot, lot_id)
                        assert orm_lot is not None
                        orm_lot.district = "Howrah"
                        orm_lot.version += 1
                        writer_db.flush()
                        write_flushed.set()
                        assert reader_done.wait(timeout=5.0), "Reader deadlocked against WAL writer"

            def _authenticated_get_harvests_during_write() -> tuple[int, list[dict]]:
                assert write_flushed.wait(timeout=5.0)
                try:
                    with TestClient(app) as reader_client:
                        resp = reader_client.get("/api/harvests", headers=farmer_hdr)
                        return resp.status_code, resp.json()
                finally:
                    reader_done.set()

            with ThreadPoolExecutor(max_workers=2) as pool:
                f_writer = pool.submit(_uncommitted_update_then_commit)
                f_reader = pool.submit(_authenticated_get_harvests_during_write)
                status_code, during_rows = f_reader.result(timeout=5.0)
                f_writer.result(timeout=5.0)

            assert status_code == 200
            assert len(during_rows) == 1
            assert during_rows[0]["district"] == "Purba Medinipur"
            assert during_rows[0]["version"] == 1

            with TestClient(app) as check_client:
                after_commit = check_client.get("/api/harvests", headers=farmer_hdr)
                assert after_commit.status_code == 200
                assert after_commit.json()[0]["district"] == "Howrah"
                assert after_commit.json()[0]["version"] == 2

            # Case 2: Uncommitted UPDATE that raises & rolls back while buyer GET /api/harvests runs
            write_flushed2 = threading.Event()
            reader_done2 = threading.Event()

            def _uncommitted_update_then_fail() -> None:
                with sf() as writer_db:
                    with pytest.raises(RuntimeError, match="forced_rollback"):
                        with atomic_write_transaction(writer_db):
                            orm_lot = writer_db.get(HarvestLot, lot_id)
                            assert orm_lot is not None
                            orm_lot.district = "ShouldNeverCommit"
                            writer_db.flush()
                            write_flushed2.set()
                            assert reader_done2.wait(timeout=5.0)
                            raise RuntimeError("forced_rollback")

            def _authenticated_buyer_get_during_failed_write() -> tuple[int, list[dict]]:
                assert write_flushed2.wait(timeout=5.0)
                try:
                    with TestClient(app) as reader_client:
                        resp = reader_client.get("/api/harvests", headers=buyer_hdr)
                        return resp.status_code, resp.json()
                finally:
                    reader_done2.set()

            with ThreadPoolExecutor(max_workers=2) as pool:
                f_writer2 = pool.submit(_uncommitted_update_then_fail)
                f_reader2 = pool.submit(_authenticated_buyer_get_during_failed_write)
                status_code2, rows2 = f_reader2.result(timeout=5.0)
                f_writer2.result(timeout=5.0)

            assert status_code2 == 200
            assert len(rows2) == 1
            assert rows2[0]["district"] == "Howrah"
            assert "min_acceptable_price_per_kg" not in rows2[0]

            with TestClient(app) as check_client:
                after_rb = check_client.get("/api/harvests", headers=farmer_hdr)
                assert after_rb.status_code == 200
                assert after_rb.json()[0]["district"] == "Howrah"

            # Case 3: Mixed concurrent readers (GET /api/harvests) and writers (POST /api/harvests)
            barrier = threading.Barrier(8)

            def _mixed_worker(idx: int) -> int:
                with TestClient(app) as worker_client:
                    barrier.wait()
                    if idx % 2 == 0:
                        resp = worker_client.post(
                            "/api/harvests",
                            json={
                                "client_request_id": str(uuid.uuid4()),
                                "flower_type": "rose",
                                "total_kg": "10.000",
                                "district": f"District-{idx}",
                            },
                            headers=farmer_hdr,
                        )
                        return resp.status_code
                    resp = worker_client.get("/api/harvests", headers=farmer_hdr)
                    return resp.status_code

            with ThreadPoolExecutor(max_workers=8) as pool:
                codes = list(pool.map(_mixed_worker, range(8)))

            assert sorted(codes) == [200, 200, 200, 200, 201, 201, 201, 201]

            with TestClient(app) as check_client:
                all_lots = check_client.get("/api/harvests", headers=farmer_hdr).json()
                assert len(all_lots) == 5  # 1 initial + 4 concurrent writes (zero lost writes)
        finally:
            engine.dispose()
