"""Regression tests for P2-02: status-aware financial explanations & exact original quantity math.

Reproduces Codex's P2-02 findings:
1. Original quantity must always be calculated as `allocated_kg + fallback_remaining_kg`
   (e.g., 40 kg allocated + 10 kg remaining = 50 kg original), never misreporting 40 out of 10 kg.
2. Text (`explanation_en`, `explanation_bn`, `explanation_hi`) and spoken TTS (`bn-IN`, `hi-IN`)
   must be strictly status-aware across `awaiting_farmer_approval`, `approved_executed`,
   `rejected_by_farmer`, `stale_rejected`, `expired`, and `no_feasible_recovery`.
3. Rejected, stale, and expired proposals must report `0.00` confirmed/projected/external revenue,
   never provide actionable approval guidance, and update stored DB explanations on transitions.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal
import uuid

from fastapi.testclient import TestClient
import pytest

from app.api.schemas import RecoveryProposalResponse
from app.config import Settings
from app.db.models import BuyerType, RecoveryProposal, RecoveryProposalStatus, TriggerReason
from app.db.session import create_db_engine, create_session_factory
from app.main import create_app
import app.optimizer.explain as explain_mod
from app.optimizer import (
    build_spoken_explanation_for_proposal,
    extract_proposal_metrics,
    resolve_proposal_explanations,
)


def _future_dt(hours: int = 6) -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=hours)


def _past_dt(minutes: int = 10) -> datetime:
    return datetime.now(timezone.utc) - timedelta(minutes=minutes)


def _make_40_alloc_10_rem_proposal(
    *,
    status: RecoveryProposalStatus,
    expires_at: datetime,
    unallocated_kg_field: Decimal = Decimal("10.000"),
    stale_stored_text: str | None = None,
) -> RecoveryProposal:
    """Build a RecoveryProposal with 40.000 kg allocated + 10.000 kg remaining = 50.000 kg original."""
    return RecoveryProposal(
        id=uuid.uuid4(),
        workspace_id=uuid.uuid4(),
        harvest_lot_id=uuid.uuid4(),
        trigger_reason=TriggerReason.MANUAL_RECHECK.value,
        unallocated_kg=unallocated_kg_field,
        status=status.value,
        allocations_json=[
            {
                "buyer_id": str(uuid.uuid4()),
                "buyer_name": "Standing Buyer A",
                "buyer_type": BuyerType.STANDING_PLATFORM.value,
                "q_i": "25.000",
                "p_i": "50.00",
                "c_i": "2.00",
                "F_i": "20.00",
                "net_inr": "1180.00",
            },
            {
                "buyer_id": str(uuid.uuid4()),
                "buyer_name": "External Trader B",
                "buyer_type": BuyerType.EXTERNAL_FARMER_CONTACT.value,
                "q_i": "15.000",
                "p_i": "45.00",
                "c_i": "1.00",
                "F_i": "10.00",
                "net_inr": "650.00",
            },
        ],
        total_net_inr=Decimal("1980.00"),
        fallback_remaining_kg=Decimal("10.000"),
        fallback_net_inr=Decimal("150.00"),
        explanation_en=stale_stored_text,
        explanation_bn=stale_stored_text,
        explanation_hi=stale_stored_text,
        expires_at=expires_at,
        created_at=datetime.now(timezone.utc) - timedelta(minutes=20),
    )


def test_original_quantity_is_allocated_plus_remaining_40_plus_10_equals_50() -> None:
    # Even when `unallocated_kg` holds `10.000` (remaining-only), original quantity MUST be 40 + 10 = 50 kg.
    prop = _make_40_alloc_10_rem_proposal(
        status=RecoveryProposalStatus.AWAITING_FARMER_APPROVAL,
        expires_at=_future_dt(2),
        unallocated_kg_field=Decimal("10.000"),
        stale_stored_text="WRONG STALE TEXT 40/10",
    )
    metrics = extract_proposal_metrics(prop)
    assert metrics.allocated_kg == Decimal("40.000")
    assert metrics.remaining_kg == Decimal("10.000")
    assert metrics.original_kg == Decimal("50.000")

    expl = resolve_proposal_explanations(prop)
    assert "40.000/50.000 kg" in expl.explanation_en
    assert "50.000 কেজির মধ্যে 40.000 কেজি" in expl.explanation_bn
    assert "50.000 किलो में से 40.000 किलो" in expl.explanation_hi
    assert "40/10" not in expl.explanation_en
    assert "WRONG STALE TEXT" not in expl.explanation_en

    spoken_bn = build_spoken_explanation_for_proposal(prop, language="bn-IN")
    spoken_hi = build_spoken_explanation_for_proposal(prop, language="hi-IN")
    assert "50 কেজির মধ্যে 40 কেজি" in spoken_bn
    assert "অবশিষ্ট 10 কেজি" in spoken_bn
    assert "50 में से 40 किलो" in spoken_hi
    assert "शेष 10 किलो" in spoken_hi


def test_invalid_statuses_never_show_approval_guidance_or_projected_revenue() -> None:
    stale_pre_approval = "Pending approval: Projected standing Rs 1180.00; confirmed prior to approval Rs 0.00."

    cases = [
        (RecoveryProposalStatus.REJECTED_BY_FARMER, _future_dt(2), ("rejected", "বাতিল", "अस्वीकार")),
        (RecoveryProposalStatus.STALE_REJECTED, _future_dt(2), ("stale", "পুরোনো", "पुराना")),
        (RecoveryProposalStatus.AWAITING_FARMER_APPROVAL, _past_dt(5), ("expired", "মেয়াদ শেষ", "समय-सीमा समाप्त")),
    ]
    for status_val, exp_at, (kw_en, kw_bn, kw_hi) in cases:
        prop = _make_40_alloc_10_rem_proposal(
            status=status_val,
            expires_at=exp_at,
            unallocated_kg_field=Decimal("50.000"),
            stale_stored_text=stale_pre_approval,
        )
        expl = resolve_proposal_explanations(prop)
        assert kw_en in expl.explanation_en.lower()
        assert "cannot be approved" in expl.explanation_en.lower()
        assert "Confirmed revenue: Rs 0.00; projected standing revenue: Rs 0.00; unconfirmed external offers: Rs 0.00" in expl.explanation_en
        assert "1180.00" not in expl.explanation_en
        assert "650.00" not in expl.explanation_en
        assert "50.000 kg" in expl.explanation_en

        assert kw_bn in expl.explanation_bn
        assert "অনুমোদন করা যাবে না" in expl.explanation_bn
        assert "নিশ্চিত আয়: ₹0.00; সম্ভাব্য স্থায়ী আয়: ₹0.00; বাহ্যিক অনিশ্চিত অফার: ₹0.00" in expl.explanation_bn
        assert "1180.00" not in expl.explanation_bn

        assert kw_hi in expl.explanation_hi
        assert "स्वीकृत नहीं किया जा सकता" in expl.explanation_hi
        assert "पुष्ट आय: ₹0.00; अनुमानित स्थायी आय: ₹0.00; अपुष्ट बाहरी ऑफ़र: ₹0.00" in expl.explanation_hi
        assert "1180.00" not in expl.explanation_hi

        spoken_bn = build_spoken_explanation_for_proposal(prop, language="bn-IN")
        spoken_hi = build_spoken_explanation_for_proposal(prop, language="hi-IN")
        assert kw_bn in spoken_bn and "অনুমোদন করা যাবে না" in spoken_bn
        assert "নিশ্চিত আয় 0 টাকা এবং সম্ভাব্য আয় 0 টাকা" in spoken_bn
        assert "1180" not in spoken_bn
        assert kw_hi in spoken_hi and "स्वीकृत नहीं किया जा सकता" in spoken_hi
        assert "पुष्ट आय 0 रुपये और अनुमानित आय 0 रुपये" in spoken_hi
        assert "1180" not in spoken_hi


def _setup_workspace_with_50kg_split(client: TestClient) -> tuple[dict[str, str], dict[str, str], str, str]:
    farmer_sess = client.post("/api/sessions/demo", json={"role": "farmer"}).json()
    fh = {"Authorization": f"Bearer {farmer_sess['access_token']}"}
    client.cookies.clear()
    buyer_sess = client.post(
        "/api/sessions/demo/switch-role", headers=fh, json={"role": "buyer"}
    ).json()
    bh = {"Authorization": f"Bearer {buyer_sess['access_token']}"}
    client.cookies.clear()

    lot = client.post(
        "/api/harvests",
        headers=fh,
        json={
            "client_request_id": str(uuid.uuid4()),
            "flower_type": "marigold",
            "total_kg": "50.000",
            "storage_condition": "shaded",
            "district": "Jalpaiguri",
            "min_acceptable_price_per_kg": "30.00",
            "fallback_net_per_kg": "15.00",
        },
    ).json()

    # 25 kg standing + 15 kg external = 40 kg allocated, 10 kg remaining fallback!
    standing_buyer = client.post(
        "/api/buyers",
        headers=bh,
        json={
            "name": "Standing Buyer A",
            "buyer_type": "standing_platform",
            "flower_type": "marigold",
            "price_per_kg": "50.00",
            "variable_cost_per_kg": "2.00",
            "fixed_trip_cost": "20.00",
            "max_capacity_kg": "25.000",
            "remaining_capacity_kg": "25.000",
            "deadline_at": _future_dt(6).isoformat(),
            "expires_at": _future_dt(4).isoformat(),
            "auto_match_authorized": True,
        },
    ).json()
    client.post(
        "/api/buyers",
        headers=fh,
        json={
            "name": "External Trader B",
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
    return fh, bh, lot["id"], standing_buyer["id"]


def test_end_to_end_lifecycle_updates_stored_explanations_and_tts_for_reject_stale_expired_approved() -> None:
    engine = create_db_engine("sqlite:///:memory:")
    session_factory = create_session_factory(engine)
    settings = Settings(app_env="test", database_url="sqlite:///:memory:")
    app = create_app(engine=engine, settings=settings, tts_client=None)

    with TestClient(app) as client:
        fh, bh, lot_id, standing_buyer_id = _setup_workspace_with_50kg_split(client)

        # 1. Active Pending Proposal (40 kg allocated + 10 kg remaining = 50 kg)
        p1 = client.post(f"/api/recovery/{lot_id}/propose", headers=fh).json()
        assert p1["status"] == "awaiting_farmer_approval"
        assert p1["confirmed_revenue_inr"] == "0.00"
        assert p1["projected_standing_net_inr"] == "1180.00"
        assert p1["unconfirmed_external_offer_net_inr"] == "650.00"
        assert "40.000/50.000 kg" in p1["explanation_en"]
        assert "50.000 কেজি" in p1["explanation_bn"] and "40.000 কেজি" in p1["explanation_bn"]

        # 2. Reject Proposal -> DB stored explanations + GET + TTS all reflect rejection & 0.00 revenues
        rej = client.post(f"/api/recovery/{p1['id']}/reject", headers=fh).json()
        assert rej["status"] == "rejected_by_farmer"
        assert rej["confirmed_revenue_inr"] == "0.00"
        assert rej["projected_standing_net_inr"] == "0.00"
        assert rej["unconfirmed_external_offer_net_inr"] == "0.00"
        assert "rejected by the farmer" in rej["explanation_en"].lower()
        assert "বাতিল করেছেন" in rej["explanation_bn"]
        assert "अस्वीकार" in rej["explanation_hi"]

        # Verify stored DB row itself was updated (no stale pre-approval text left in DB)
        with session_factory() as db:
            db_p1 = db.get(RecoveryProposal, uuid.UUID(p1["id"]))
            assert db_p1 is not None
            assert "rejected by the farmer" in (db_p1.explanation_en or "").lower()
            assert "বাতিল করেছেন" in (db_p1.explanation_bn or "")
            assert "अस्वीकार" in (db_p1.explanation_hi or "")

        tts_rej = client.post(
            "/api/voice/tts", headers=fh, json={"proposal_id": p1["id"], "language": "bn-IN"}
        ).json()
        assert "বাতিল করেছেন" in tts_rej["text"]
        assert "অনুমোদন করা যাবে না" in tts_rej["spoken_text"]
        assert "1180" not in tts_rej["spoken_text"]

        # 3. Stale Proposal (buyer changes price before approval -> 409 stale_rejected)
        p2 = client.post(f"/api/recovery/{lot_id}/propose", headers=fh).json()
        client.patch(
            f"/api/buyers/{standing_buyer_id}",
            headers=bh,
            json={"price_per_kg": "48.00"},
        )
        r_stale = client.post(f"/api/recovery/{p2['id']}/approve", headers=fh)
        assert r_stale.status_code == 409
        p2_after = client.get(f"/api/recovery/{p2['id']}", headers=fh).json()
        assert p2_after["status"] == "stale_rejected"
        assert p2_after["confirmed_revenue_inr"] == "0.00"
        assert p2_after["projected_standing_net_inr"] == "0.00"
        assert p2_after["unconfirmed_external_offer_net_inr"] == "0.00"
        assert "stale" in p2_after["explanation_en"].lower()
        assert "অনুমোদন করা যাবে না" in p2_after["explanation_bn"]

        with session_factory() as db:
            db_p2 = db.get(RecoveryProposal, uuid.UUID(p2["id"]))
            assert db_p2 is not None
            assert "stale" in (db_p2.explanation_en or "").lower()
            assert "পুরোনো" in (db_p2.explanation_bn or "")

        # 4. Expired Proposal (expires_at moved into past without DB status mutation)
        p3 = client.post(f"/api/recovery/{lot_id}/propose", headers=fh).json()
        with session_factory() as db:
            db_p3 = db.get(RecoveryProposal, uuid.UUID(p3["id"]))
            assert db_p3 is not None
            db_p3.expires_at = _past_dt(15)
            db.commit()

        p3_exp = client.get(f"/api/recovery/{p3['id']}", headers=fh).json()
        assert p3_exp["status"] == "expired"
        assert p3_exp["confirmed_revenue_inr"] == "0.00"
        assert p3_exp["projected_standing_net_inr"] == "0.00"
        assert p3_exp["unconfirmed_external_offer_net_inr"] == "0.00"
        assert "expired" in p3_exp["explanation_en"].lower()
        assert "মেয়াদ শেষ" in p3_exp["explanation_bn"]
        assert "समय-सीमा समाप्त" in p3_exp["explanation_hi"]

        # DB state machine stays untouched (`awaiting_farmer_approval`) on passive read
        with session_factory() as db:
            db_p3_read = db.get(RecoveryProposal, uuid.UUID(p3["id"]))
            assert db_p3_read is not None
            assert db_p3_read.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL.value

        tts_exp = client.post(
            "/api/voice/tts", headers=fh, json={"proposal_id": p3["id"], "language": "hi-IN"}
        ).json()
        assert tts_exp["proposal_status"] == "expired"
        assert "समय-सीमा समाप्त" in tts_exp["text"]
        assert "स्वीकृत नहीं किया जा सकता" in tts_exp["spoken_text"]

        # Expired proposal MUST NOT be approvable -> 409 stale_rejected with proposal_expired & 0 orders
        r_exp_approve = client.post(f"/api/recovery/{p3['id']}/approve", headers=fh)
        assert r_exp_approve.status_code == 409
        assert r_exp_approve.json()["detail"]["proposal_status"] == "stale_rejected"
        assert "proposal_expired" in r_exp_approve.json()["detail"]["reasons"]
        assert client.get("/api/orders", headers=fh).json() == []
        assert client.get(f"/api/recovery/{p3['id']}", headers=fh).json()["status"] == "stale_rejected"

        # 5. Approved Proposal -> confirmed standing revenue, 0.00 projected, external still unconfirmed
        p4 = client.post(f"/api/recovery/{lot_id}/propose", headers=fh).json()
        app_resp = client.post(f"/api/recovery/{p4['id']}/approve", headers=fh).json()
        # Standing buyer is now at 48.00/kg: 25 * (48 - 2) - 20 = 1130.00 confirmed; external = 650.00 unconfirmed
        assert app_resp["proposal"]["status"] == "approved_executed"
        assert app_resp["proposal"]["confirmed_revenue_inr"] == "1130.00"
        assert app_resp["proposal"]["projected_standing_net_inr"] == "0.00"
        assert app_resp["proposal"]["unconfirmed_external_offer_net_inr"] == "650.00"
        assert "approved and executed" in app_resp["proposal"]["explanation_en"].lower()
        assert "1130.00" in app_resp["proposal"]["explanation_bn"]
        assert "650.00" in app_resp["proposal"]["explanation_bn"]
        assert "prior to approval" not in app_resp["proposal"]["explanation_en"].lower()

        tts_app = client.post(
            "/api/voice/tts", headers=fh, json={"proposal_id": p4["id"], "language": "bn-IN"}
        ).json()
        assert tts_app["proposal_status"] == "approved_executed"
        assert "1130 টাকা নিশ্চিত হয়েছে" in tts_app["spoken_text"]
        assert "650 টাকা অপেক্ষমাণ" in tts_app["spoken_text"]
        assert "50 কেজির মধ্যে 40 কেজি" in tts_app["spoken_text"]

    engine.dispose()


def test_single_effective_status_resolution_prevents_expiry_boundary_split_brain(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-02 re-audit: resolve effective status ONCE per response & TTS call at expiry boundary."""
    boundary_exp = datetime(2026, 12, 24, 15, 0, 0, tzinfo=timezone.utc)
    prop = _make_40_alloc_10_rem_proposal(
        status=RecoveryProposalStatus.AWAITING_FARMER_APPROVAL,
        expires_at=boundary_exp,
        unallocated_kg_field=Decimal("50.000"),
    )

    # Clock ticks from 1s BEFORE expiry on call 1 to 1s AFTER expiry on call 2.
    # If status were resolved twice, status/revenue would be pending while explanation would be expired!
    clock_ticks = [
        boundary_exp - timedelta(seconds=1),
        boundary_exp + timedelta(seconds=1),
    ]
    calls = 0

    def ticking_utcnow() -> datetime:
        nonlocal calls
        val = clock_ticks[min(calls, len(clock_ticks) - 1)]
        calls += 1
        return val

    monkeypatch.setattr(explain_mod, "utcnow", ticking_utcnow)

    resp = RecoveryProposalResponse.from_orm_proposal(prop)
    assert calls == 1
    assert resp.status == RecoveryProposalStatus.AWAITING_FARMER_APPROVAL
    assert resp.projected_standing_net_inr == Decimal("1180.00")
    assert "pending" in (resp.explanation_en or "").lower()
    assert "expired" not in (resp.explanation_en or "").lower()

    # Next call sees post-expiry tick -> status="expired", zero revenues, and expired explanations agree!
    resp_exp = RecoveryProposalResponse.from_orm_proposal(prop)
    assert calls == 2
    assert resp_exp.status == "expired"
    assert resp_exp.confirmed_revenue_inr == Decimal("0.00")
    assert resp_exp.projected_standing_net_inr == Decimal("0.00")
    assert resp_exp.unconfirmed_external_offer_net_inr == Decimal("0.00")
    assert "expired" in (resp_exp.explanation_en or "").lower()

    # Also verify POST /api/voice/tts resolves effective status ONCE per request
    engine = create_db_engine("sqlite:///:memory:")
    session_factory = create_session_factory(engine)
    settings = Settings(app_env="test", database_url="sqlite:///:memory:")
    app = create_app(engine=engine, settings=settings, tts_client=None)
    with TestClient(app) as client:
        fh, _bh, lot_id, _sb = _setup_workspace_with_50kg_split(client)
        p = client.post(f"/api/recovery/{lot_id}/propose", headers=fh).json()
        with session_factory() as db:
            db_p = db.get(RecoveryProposal, uuid.UUID(p["id"]))
            assert db_p is not None
            db_p.expires_at = boundary_exp
            db.commit()

        calls = 0
        tts_r = client.post(
            "/api/voice/tts", headers=fh, json={"proposal_id": p["id"], "language": "bn-IN"}
        ).json()
        assert calls == 1
        assert tts_r["proposal_status"] == "awaiting_farmer_approval"
        assert "মেয়াদ শেষ" not in tts_r["text"]
        assert "মেয়াদ শেষ" not in tts_r["spoken_text"]
    engine.dispose()
