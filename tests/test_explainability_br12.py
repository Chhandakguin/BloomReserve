"""Tests for Phase 2.5 BR12 Deterministic Multilingual Explainability, TTS Fallback & Hindi District Mapping."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
from typing import Any
import uuid

from fastapi.testclient import TestClient
import pytest

from app.config import Settings
from app.db.models import BuyerType, FlowerType
from app.db.session import create_db_engine
from app.main import create_app
from app.optimizer import (
    BuyerCandidate,
    HarvestLotInput,
    build_deterministic_explanations,
    optimize_split_lot,
)
from app.risk.weather import resolve_lot_coordinates
from app.voice import (
    TTSResult,
    VoiceMalformedResponseError,
    VoiceProviderUnavailableError,
)


def _future_dt(hours: int = 6) -> datetime:
    return datetime.now(timezone.utc) + timedelta(hours=hours)


def _fake_mp3_bytes() -> bytes:
    return b"ID3\x03\x00\x00\x00\x00\x00\x00" + bytes([0xFF, 0xFB, 0x90, 0x00]) + b"\x00" * 32


class FakeTTSClient:
    def __init__(self, outcome: TTSResult | Exception) -> None:
        self._outcome = outcome
        self.calls: list[dict[str, Any]] = []

    def synthesize_speech(
        self,
        text: str,
        *,
        language: str,
        container: str,
        timeout_seconds: float,
    ) -> TTSResult:
        self.calls.append(
            {
                "text": text,
                "language": language,
                "container": container,
                "timeout_seconds": timeout_seconds,
            }
        )
        if isinstance(self._outcome, Exception):
            raise self._outcome
        return self._outcome


def test_deterministic_trilingual_explanations_preserve_decimals_and_revenue_separation() -> None:
    now = datetime.now(timezone.utc)
    lot = HarvestLotInput(
        harvest_lot_id=uuid.uuid4(),
        flower_type=FlowerType.MARIGOLD,
        unallocated_kg=Decimal("50.000"),
        min_acceptable_price_per_kg=Decimal("30.00"),
        fallback_net_per_kg=Decimal("10.00"),
        lot_version=1,
    )
    standing = BuyerCandidate(
        buyer_id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
        name="Howrah Florist",
        buyer_type=BuyerType.STANDING_PLATFORM,
        flower_type=FlowerType.MARIGOLD,
        price_per_kg=Decimal("42.50"),
        variable_cost_per_kg=Decimal("2.25"),
        fixed_trip_cost=Decimal("15.00"),
        remaining_capacity_kg=Decimal("25.000"),
        expires_at=now + timedelta(hours=4),
        deadline_at=now + timedelta(hours=5),
        auto_match_authorized=True,
    )
    external = BuyerCandidate(
        buyer_id=uuid.UUID("00000000-0000-0000-0000-000000000002"),
        name="Siliguri Trader",
        buyer_type=BuyerType.EXTERNAL_FARMER_CONTACT,
        flower_type=FlowerType.MARIGOLD,
        price_per_kg=Decimal("36.00"),
        variable_cost_per_kg=Decimal("1.00"),
        fixed_trip_cost=Decimal("20.00"),
        remaining_capacity_kg=Decimal("20.000"),
        expires_at=now + timedelta(hours=4),
        deadline_at=now + timedelta(hours=5),
        auto_match_authorized=False,
    )
    too_expensive_trip = BuyerCandidate(
        buyer_id=uuid.UUID("00000000-0000-0000-0000-000000000003"),
        name="High Trip Buyer",
        buyer_type=BuyerType.STANDING_PLATFORM,
        flower_type=FlowerType.MARIGOLD,
        price_per_kg=Decimal("32.00"),
        variable_cost_per_kg=Decimal("0.00"),
        fixed_trip_cost=Decimal("900.00"),
        remaining_capacity_kg=Decimal("5.000"),
        expires_at=now + timedelta(hours=4),
        deadline_at=now + timedelta(hours=5),
        auto_match_authorized=True,
    )

    opt = optimize_split_lot(lot, [standing, external, too_expensive_trip], now=now)
    assert opt.is_feasible is True
    # Standing leg: 25 * (42.50 - 2.25) - 15 = 1006.25 - 15 = 991.25
    # External leg: 20 * (36.00 - 1.00) - 20 = 700 - 20 = 680.00
    # Residual fallback: 5 * 10.00 = 50.00; Total = 1721.25; Baseline = 500.00; Gain = +1221.25
    expl = build_deterministic_explanations(opt)

    for text in (expl.explanation_en, expl.explanation_bn, expl.explanation_hi):
        assert "1721.25" in text
        assert "500.00" in text
        assert "1221.25" in text
        assert "991.25" in text
        assert "680.00" in text
        assert "50.00" in text
        assert "42.50" in text
        assert "2.25" in text
        assert "15.00" in text
        assert "25.000" in text
        assert "20.000" in text
        assert "0.00" in text
        assert "Howrah Florist" in text
        assert "Siliguri Trader" in text

    assert "স্থায়ী ক্রেতা" in expl.explanation_bn
    assert "বাহ্যিক" in expl.explanation_bn
    assert "অনুমোদনের আগে নিশ্চিত আয়: ₹0.00" in expl.explanation_bn
    assert "নির্দিষ্ট পরিবহণ খরচ" in expl.explanation_bn
    assert "स्थायी खरीदार" in expl.explanation_hi
    assert "बाहरी" in expl.explanation_hi
    assert "अनुमोदन से पहले पुष्ट आय: ₹0.00" in expl.explanation_hi


def test_deterministic_infeasible_explanations_cite_reasons_and_zero_revenue() -> None:
    now = datetime.now(timezone.utc)
    lot = HarvestLotInput(
        harvest_lot_id=uuid.uuid4(),
        flower_type=FlowerType.ROSE,
        unallocated_kg=Decimal("30.000"),
        min_acceptable_price_per_kg=Decimal("60.00"),
        fallback_net_per_kg=Decimal("20.00"),
        lot_version=1,
    )
    low_floor_buyer = BuyerCandidate(
        buyer_id=uuid.uuid4(),
        name="Low Price Co",
        buyer_type=BuyerType.STANDING_PLATFORM,
        flower_type=FlowerType.ROSE,
        price_per_kg=Decimal("45.00"),
        variable_cost_per_kg=Decimal("0.00"),
        fixed_trip_cost=Decimal("0.00"),
        remaining_capacity_kg=Decimal("30.000"),
        expires_at=now + timedelta(hours=3),
        deadline_at=now + timedelta(hours=4),
        auto_match_authorized=True,
    )

    opt = optimize_split_lot(lot, [low_floor_buyer], now=now)
    assert opt.is_feasible is False
    expl = build_deterministic_explanations(opt)

    for text in (expl.explanation_en, expl.explanation_bn, expl.explanation_hi):
        assert "600.00" in text
        assert "30.000" in text
        assert "20.00" in text
        assert "60.00" in text
        assert "Low Price Co" in text
        assert "0.00" in text

    assert "গোলাপ ফুল" in expl.explanation_bn
    assert "অসম্ভব হওয়ার কারণ" in expl.explanation_bn
    assert "गुलाब फूल" in expl.explanation_hi
    assert "असंभव होने का कारण" in expl.explanation_hi


@pytest.mark.parametrize(
    ("district_input", "expected_source", "expected_lat_approx"),
    [
        ("जलपाईगुड़ी", "district_lookup", 26.543),
        ("जलपाईगुड़ी जिला", "district_lookup", 26.543),
        ("पांशकुरा", "district_lookup", 22.397),
        ("पांशकुरा जिला", "district_lookup", 22.397),
        ("पूर्व मेदिनीपुर", "district_lookup", 22.075),
        ("नदिया", "district_lookup", 23.471),
        ("কালিম্পং জেলা", "district_lookup", 27.060),
        ("Nadia district", "district_lookup", 23.471),
        ("अज्ञात गांव जिला", "none", None),
    ],
)
def test_hindi_and_bengali_district_coordinate_mapping(
    district_input: str, expected_source: str, expected_lat_approx: float | None
) -> None:
    lat, lng, src = resolve_lot_coordinates(None, None, district_input)
    assert src == expected_source
    if expected_lat_approx is None:
        assert lat is None and lng is None
    else:
        assert lat == pytest.approx(expected_lat_approx, abs=0.01)
        assert lng is not None


def _bootstrap_workspace_with_proposal(
    client: TestClient,
) -> tuple[dict[str, str], dict[str, str], str]:
    farmer_sess = client.post("/api/sessions/demo", json={"role": "farmer"}).json()
    farmer_headers = {"Authorization": f"Bearer {farmer_sess['access_token']}"}
    client.cookies.clear()

    switched = client.post(
        "/api/sessions/demo/switch-role",
        headers=farmer_headers,
        json={"role": "buyer"},
    ).json()
    buyer_headers = {"Authorization": f"Bearer {switched['access_token']}"}
    client.cookies.clear()

    lot = client.post(
        "/api/harvests",
        headers=farmer_headers,
        json={
            "client_request_id": str(uuid.uuid4()),
            "flower_type": "marigold",
            "total_kg": "40.000",
            "storage_condition": "shaded",
            "district": "जलपाईगुड़ी जिला",
            "min_acceptable_price_per_kg": "30.00",
            "fallback_net_per_kg": "10.00",
        },
    ).json()

    buyer = client.post(
        "/api/buyers",
        headers=buyer_headers,
        json={
            "name": "Kolkata Buyer",
            "buyer_type": "standing_platform",
            "flower_type": "marigold",
            "price_per_kg": "50.00",
            "variable_cost_per_kg": "2.00",
            "fixed_trip_cost": "20.00",
            "max_capacity_kg": "40.000",
            "remaining_capacity_kg": "40.000",
            "deadline_at": _future_dt(6).isoformat(),
            "expires_at": _future_dt(4).isoformat(),
            "auto_match_authorized": True,
        },
    ).json()

    prop = client.post(
        f"/api/recovery/{lot['id']}/propose",
        headers=farmer_headers,
        json={"trigger_reason": "manual_recheck", "include_external_contacts": True},
    ).json()

    return farmer_headers, buyer_headers, prop["id"]


def test_recovery_transactions_independent_of_ai_and_tts_endpoint_works_with_fallback() -> None:
    engine = create_db_engine("sqlite:///:memory:")
    # Zero external AI keys configured; Financial transactions + explanations still succeed!
    settings = Settings(
        app_env="test",
        database_url="sqlite:///:memory:",
        groq_api_key="",
        gnani_api_key="",
        sarvam_api_key="",
        voice_rate_limit_per_minute=10,
    )
    fake_tts = FakeTTSClient(
        TTSResult(
            audio_bytes=_fake_mp3_bytes(),
            mime_type="audio/mpeg",
            container="mp3",
            provider_name="gnani_timbre_v3",
            provider_model="timbre-v3.0",
            voice="Shivani",
            latency_ms=410.0,
        )
    )
    app = create_app(engine=engine, settings=settings, tts_client=fake_tts)

    with TestClient(app) as client:
        farmer_h, buyer_h, proposal_id = _bootstrap_workspace_with_proposal(client)
        prop = client.get(f"/api/recovery/{proposal_id}", headers=farmer_h).json()
        assert prop["confirmed_revenue_inr"] == "0.00"
        assert prop["projected_standing_net_inr"] == "1900.00"
        assert prop["explanation_bn"] and "1900.00" in prop["explanation_bn"]
        assert prop["explanation_hi"] and "1900.00" in prop["explanation_hi"]

        # Proposal approval succeeds cleanly without any external AI involvement.
        approved = client.post(f"/api/recovery/{proposal_id}/approve", headers=farmer_h).json()
        assert approved["confirmed_revenue_inr"] == "1900.00"

        # Authenticated Bengali TTS on approved proposal_id uses post-approval explanation_bn
        tts_bn = client.post(
            "/api/voice/tts",
            headers=farmer_h,
            json={"proposal_id": proposal_id, "language": "bn-IN", "container": "mp3"},
        )
        assert tts_bn.status_code == 200
        b_bn = tts_bn.json()
        assert b_bn["tts_status"] == "ok"
        assert b_bn["fallback_to_text"] is False
        assert b_bn["text"] == approved["proposal"]["explanation_bn"]
        assert b_bn["text"] != prop["explanation_bn"]
        assert "1900" in b_bn["spoken_text"]
        assert "নিশ্চিত হয়েছে" in b_bn["spoken_text"]
        assert len(base64.b64decode(b_bn["audio"]["audio_base64"])) > 16
        assert fake_tts.calls[0]["language"] == "bn-IN"
        assert fake_tts.calls[0]["text"] == b_bn["spoken_text"]

        # Authenticated Hindi TTS uses post-approval proposal.explanation_hi
        tts_hi = client.post(
            "/api/voice/tts",
            headers=farmer_h,
            json={"proposal_id": proposal_id, "language": "hi-IN"},
        )
        assert tts_hi.status_code == 200
        assert tts_hi.json()["text"] == approved["proposal"]["explanation_hi"]
        assert fake_tts.calls[1]["language"] == "hi-IN"

        # Reject ambiguous dual source (proposal_id + custom text) -> 422
        r_both = client.post(
            "/api/voice/tts",
            headers=farmer_h,
            json={"proposal_id": proposal_id, "text": "spoofed Rs 999999"},
        )
        assert r_both.status_code == 422

        # Authorization checks: unauth 401, buyer 403, cross-workspace farmer 403, missing 404
        client.cookies.clear()
        assert client.post("/api/voice/tts", json={"text": "hello"}).status_code == 401
        assert client.post("/api/voice/tts", headers=buyer_h, json={"proposal_id": proposal_id}).status_code == 403

        other_farmer = client.post("/api/sessions/demo", json={"role": "farmer"}).json()
        client.cookies.clear()
        other_h = {"Authorization": f"Bearer {other_farmer['access_token']}"}
        assert client.post("/api/voice/tts", headers=other_h, json={"proposal_id": proposal_id}).status_code == 403
        assert client.post("/api/voice/tts", headers=farmer_h, json={"proposal_id": str(uuid.uuid4())}).status_code == 404

    engine.dispose()


@pytest.mark.parametrize(
    ("tts_client", "expected_reason"),
    [
        (None, "tts_disabled"),
        (FakeTTSClient(VoiceProviderUnavailableError("Gnani 429")), "provider_unavailable"),
        (FakeTTSClient(VoiceMalformedResponseError("Bad audio")), "malformed_tts_audio"),
    ],
)
def test_tts_provider_failure_degrades_gracefully_to_text_fallback(
    tts_client: Any,
    expected_reason: str,
) -> None:
    engine = create_db_engine("sqlite:///:memory:")
    settings = Settings(app_env="test", database_url="sqlite:///:memory:", voice_rate_limit_per_minute=2)
    app = create_app(engine=engine, settings=settings, tts_client=tts_client)

    with TestClient(app) as client:
        farmer_h, _buyer_h, proposal_id = _bootstrap_workspace_with_proposal(client)
        r = client.post(
            "/api/voice/tts",
            headers=farmer_h,
            json={"proposal_id": proposal_id, "language": "bn-IN"},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["tts_status"] == "unavailable"
        assert body["fallback_to_text"] is True
        assert body["fallback_reason"] == expected_reason
        assert body["audio"] is None
        assert "1900.00" in body["text"]

        # Rate limit still enforces 429 + Retry-After on repeated TTS calls
        r2 = client.post("/api/voice/tts", headers=farmer_h, json={"text": "পুনরায় চেষ্টা"})
        assert r2.status_code == 200
        r3 = client.post("/api/voice/tts", headers=farmer_h, json={"text": "সীমা পরীক্ষা"})
        assert r3.status_code == 429
        assert int(r3.headers["retry-after"]) >= 1

    engine.dispose()
