"""Phase 2.3 Tests — Scientific Freshness Risk Engine (BR03) & BR02 Ambiguity Fix.

Covers:
- BR02 insufficient-clarity non-flower abstention (`is_flower_harvest=false` + `insufficient` -> `uncertain`)
- Open-Meteo JSON schema, bounds, UTC timestamp parsing, staleness rejection, and network/HTTP failure handling
- Coordinate resolution from explicit `(lat, lng)` and district lookup (`Panskura`, `জলপাইগুড়ি`, etc.)
- Deterministic ICAR-grounded qualitative risk rules (`lower_risk`, `elevated_risk`, `uncertain`)
- Strict abstention on rejected, uncertain, missing-location, errored, or stale weather evidence
- Zero invented shelf-life hours, decay coefficients, or universal temperature thresholds
- Lock-free execution of Groq Vision + Open-Meteo outside DB locks and atomic `409` stale write protection
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import io
import json
from pathlib import Path
import tempfile
import threading
from typing import Any
import uuid

from fastapi.testclient import TestClient
import httpx
from PIL import Image
from pydantic import SecretStr
import pytest

from app.api.harvests import get_vision_client, get_weather_client
from app.config import Settings
from app.db.models import (
    FlowerType,
    FreshnessRisk,
    ObservedCondition,
    StorageCondition,
    VisionClarity,
)
from app.db.session import create_db_engine, init_db
from app.main import create_app
from app.risk import (
    ICAR_RESEARCH_REFERENCE,
    OpenMeteoWeatherClient,
    WeatherFetchResult,
    WeatherObservation,
    assess_freshness_risk,
    parse_open_meteo_payload,
    resolve_lot_coordinates,
)
from app.vision import VisionAssessment, assert_no_forbidden_claims, evaluate_vision_gates
from tests.conftest import TEST_SESSION_SECRET


def _future_iso(hours: int = 4) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def _make_jpeg_bytes(size: tuple[int, int] = (240, 240)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (240, 175, 20)).save(buf, format="JPEG")
    return buf.getvalue()


class FakeVisionClient:
    def __init__(self, payload: dict[str, Any]) -> None:
        self.payload = payload

    def inspect_image_json(
        self,
        *,
        data_url: str,
        model: str,
        timeout_seconds: float,
    ) -> tuple[str, float]:
        return json.dumps(self.payload), 25.0


class FakeWeatherClient:
    def __init__(
        self,
        result: WeatherFetchResult,
        *,
        on_fetch_hook: Any = None,
    ) -> None:
        self.result = result
        self.on_fetch_hook = on_fetch_hook
        self.call_count = 0
        self.last_coords: tuple[float, float] | None = None

    def fetch_current(
        self,
        *,
        lat: float,
        lng: float,
        timeout_seconds: float,
        max_stale_minutes: int,
    ) -> WeatherFetchResult:
        self.call_count += 1
        self.last_coords = (lat, lng)
        if self.on_fetch_hook is not None:
            self.on_fetch_hook()
        return self.result


def _make_vision_assessment(
    condition: ObservedCondition,
    *,
    is_flower: bool | None = True,
    clarity: VisionClarity = VisionClarity.SUFFICIENT,
    flower_type: FlowerType = FlowerType.MARIGOLD,
) -> VisionAssessment:
    return VisionAssessment(
        vision_gate1_is_flower=is_flower,
        vision_gate2_clarity=clarity,
        observed_condition=condition,
        detected_flower_type=flower_type if is_flower else None,
        flower_name_bn="গাঁদা ফুল",
        lot_flower_mismatch=False,
        visual_notes_en="Observational test note.",
        visual_notes_bn="দৃশ্যমান পর্যবেক্ষণ পরীক্ষা।",
        abstained=condition == ObservedCondition.UNCERTAIN,
        abstention_reason="test" if condition == ObservedCondition.UNCERTAIN else None,
        sanitized_cues=[],
        provider_model="qwen/qwen3.8-27b",
        provider_latency_ms=30.0,
    )


def _fresh_weather(
    *,
    temp_c: float = 20.9,
    rh_pct: float = 65.0,
    rain_mm: float = 0.0,
    minutes_ago: int = 10,
) -> WeatherFetchResult:
    now = datetime.now(timezone.utc)
    obs = WeatherObservation(
        temperature_c=temp_c,
        humidity_pct=rh_pct,
        precipitation_mm=rain_mm,
        observed_at=now - timedelta(minutes=minutes_ago),
        fetched_at=now,
        latitude=26.543,
        longitude=88.72,
        timezone_label="UTC",
    )
    return WeatherFetchResult(
        status="ok",
        coordinate_source="lot_coordinates",
        latitude=26.543,
        longitude=88.72,
        observation=obs,
    )


def _setup_demo_tokens(
    client: TestClient,
) -> tuple[str, dict[str, str], dict[str, str]]:
    r_f = client.post("/api/sessions/demo", json={"role": "farmer"})
    assert r_f.status_code == 201
    farmer_hdr = {"Authorization": f"Bearer {r_f.json()['access_token']}"}
    r_b = client.post(
        "/api/sessions/demo/switch-role",
        json={"role": "buyer"},
        headers=farmer_hdr,
    )
    assert r_b.status_code == 200
    buyer_hdr = {"Authorization": f"Bearer {r_b.json()['access_token']}"}
    client.cookies.clear()
    return r_f.json()["workspace_id"], farmer_hdr, buyer_hdr


# ---------------------------------------------------------------------------
# 1. BR02 Insufficient-Clarity Ambiguity Fix
# ---------------------------------------------------------------------------


def test_br02_insufficient_clarity_with_false_flower_flag_abstains_instead_of_rejecting() -> None:
    """Reproduces B19/B20 pattern: severe darkness/pixelation where model reports
    `is_flower_harvest=false`, `image_clarity='insufficient'`, `observed_condition='rejected'`.
    Identification is unreliable under insufficient clarity -> must abstain as `uncertain`.
    """
    raw = json.dumps(
        {
            "is_flower_harvest": False,
            "image_clarity": "insufficient",
            "detected_flower_type": None,
            "observed_condition": "rejected",
            "visible_cues": ["non_flower_subject"],
        }
    )
    res = evaluate_vision_gates(
        raw,
        lot_flower_type=FlowerType.JASMINE,
        provider_model="qwen/qwen3.8-27b",
        provider_latency_ms=850.0,
    )
    assert res.vision_gate1_is_flower is None
    assert res.vision_gate2_clarity == VisionClarity.INSUFFICIENT
    assert res.observed_condition == ObservedCondition.UNCERTAIN
    assert res.abstained is True
    assert res.abstention_reason == "insufficient_clarity_unreliable_identification"
    assert "non_flower_subject" not in res.sanitized_cues
    assert_no_forbidden_claims(res.visual_notes_en)
    assert_no_forbidden_claims(res.visual_notes_bn)


# ---------------------------------------------------------------------------
# 2. Coordinate Lookup, Open-Meteo Validation & Staleness Handling
# ---------------------------------------------------------------------------


def test_coordinate_resolution_supports_explicit_and_bengali_english_districts() -> None:
    lat, lng, src = resolve_lot_coordinates(22.41, 87.74, "Panskura")
    assert (lat, lng, src) == (22.41, 87.74, "lot_coordinates")

    lat_bn, lng_bn, src_bn = resolve_lot_coordinates(None, None, " জলপাইগুড়ি ")
    assert src_bn == "district_lookup"
    assert lat_bn == pytest.approx(26.543)
    assert lng_bn == pytest.approx(88.72)

    lat_none, lng_none, src_none = resolve_lot_coordinates(None, None, "UnknownVillage")
    assert (lat_none, lng_none, src_none) == (None, None, "none")


def test_open_meteo_payload_validation_and_staleness() -> None:
    now = datetime(2026, 12, 24, 13, 0, 0, tzinfo=timezone.utc)

    # Valid fresh payload with explicit Asia/Kolkata +05:30 offset (18:15 IST == 12:45 UTC, 15m old)
    ok_res = parse_open_meteo_payload(
        {
            "latitude": 26.54,
            "longitude": 88.72,
            "utc_offset_seconds": 19800,
            "timezone_abbreviation": "GMT+5:30",
            "current": {
                "time": "2026-12-24T18:15",
                "temperature_2m": 17.7,
                "relative_humidity_2m": 65,
                "precipitation": 0.0,
            },
        },
        requested_lat=26.54,
        requested_lng=88.72,
        fetched_at=now,
        max_stale_minutes=180,
    )
    assert ok_res.status == "ok"
    assert ok_res.observation is not None
    assert ok_res.observation.temperature_c == 17.7
    assert ok_res.observation.humidity_pct == 65.0
    assert ok_res.observation.precipitation_mm == 0.0
    assert ok_res.observation.observed_at == datetime(
        2026, 12, 24, 12, 45, 0, tzinfo=timezone.utc
    )

    # Stale timestamp (4 hours old > 180 min) -> stale_weather while preserving observed_at
    stale_res = parse_open_meteo_payload(
        {
            "latitude": 26.54,
            "longitude": 88.72,
            "current": {
                "time": "2026-12-24T08:30:00Z",
                "temperature_2m": 24.0,
                "relative_humidity_2m": 60,
                "precipitation": 0.0,
            },
        },
        requested_lat=26.54,
        requested_lng=88.72,
        fetched_at=now,
        max_stale_minutes=180,
    )
    assert stale_res.status == "stale_weather"
    assert stale_res.observation is not None
    assert stale_res.observation.observed_at == datetime(
        2026, 12, 24, 8, 30, 0, tzinfo=timezone.utc
    )

    # Malformed payloads: out-of-range humidity, negative rain, boolean temperature, invalid JSON shape
    for bad_payload in [
        [],
        {},
        {"latitude": 26.54, "longitude": 88.72, "current": {"time": "2026-12-24T12:45:00Z", "temperature_2m": True, "relative_humidity_2m": 60, "precipitation": 0}},
        {"latitude": 26.54, "longitude": 88.72, "current": {"time": "2026-12-24T12:45:00Z", "temperature_2m": 22.0, "relative_humidity_2m": 150, "precipitation": 0}},
        {"latitude": 26.54, "longitude": 88.72, "current": {"time": "2026-12-24T12:45:00Z", "temperature_2m": 22.0, "relative_humidity_2m": 60, "precipitation": -0.5}},
        {"latitude": 26.54, "longitude": 88.72, "current": {"time": "not-a-timestamp", "temperature_2m": 22.0, "relative_humidity_2m": 60, "precipitation": 0}},
    ]:
        bad_res = parse_open_meteo_payload(
            bad_payload,
            requested_lat=26.54,
            requested_lng=88.72,
            fetched_at=now,
            max_stale_minutes=180,
        )
        assert bad_res.status == "malformed_response"


def test_p2_05_open_meteo_coordinate_grid_tolerance_mismatch_and_invalid_coords() -> None:
    """P2-05 regression: validate returned Open-Meteo coordinates against requested coordinates."""
    now = datetime(2026, 12, 24, 13, 0, 0, tzinfo=timezone.utc)
    valid_current = {
        "time": "2026-12-24T12:45:00Z",
        "temperature_2m": 21.5,
        "relative_humidity_2m": 64.0,
        "precipitation": 0.0,
    }

    # 1. Nearby valid Open-Meteo grid-snapped coordinates (~1.15 km real Jalpaiguri snap & ~25 km cell snap) -> ok
    for near_lat, near_lng in ((26.53778, 88.71004), (26.75, 88.80)):
        ok_res = parse_open_meteo_payload(
            {"latitude": near_lat, "longitude": near_lng, "current": valid_current},
            requested_lat=26.543,
            requested_lng=88.720,
            fetched_at=now,
            max_stale_minutes=180,
        )
        assert ok_res.status == "ok"
        assert ok_res.observation is not None

    # 2. Geographically mismatched responses (Kolkata ~440 km, London ~7900 km, or 0.6° ~67 km away)
    #    must be rejected as unavailable weather evidence (`coordinate_mismatch`) -> FreshnessRisk.UNCERTAIN!
    vision_fresh = VisionAssessment(
        vision_gate1_is_flower=True,
        vision_gate2_clarity=VisionClarity.SUFFICIENT,
        observed_condition=ObservedCondition.FRESH,
        detected_flower_type=FlowerType.MARIGOLD,
        flower_name_bn="গাঁদা ফুল",
        lot_flower_mismatch=False,
        visual_notes_en="Fresh blooms.",
        visual_notes_bn="সতেজ ফুল।",
        abstained=False,
        abstention_reason=None,
        sanitized_cues=["bright_petals"],
        provider_model="qwen/qwen3.8-27b",
        provider_latency_ms=10.0,
    )
    for far_lat, far_lng in ((22.572, 88.363), (51.507, -0.128), (27.15, 88.720)):
        mismatch_res = parse_open_meteo_payload(
            {"latitude": far_lat, "longitude": far_lng, "current": valid_current},
            requested_lat=26.543,
            requested_lng=88.720,
            fetched_at=now,
            max_stale_minutes=180,
        )
        assert mismatch_res.status == "coordinate_mismatch"
        assert mismatch_res.observation is None

        risk = assess_freshness_risk(
            flower_type=FlowerType.MARIGOLD,
            storage_condition=StorageCondition.REFRIGERATED,
            vision=vision_fresh,
            weather_result=mismatch_res,
        )
        assert risk.freshness_risk == FreshnessRisk.UNCERTAIN
        assert risk.weather_temp_c is None
        assert risk.weather_humidity_pct is None
        assert risk.weather_rain_mm is None

    # 3. Missing, non-numeric, boolean, non-finite, or out-of-range returned coordinates -> malformed_response
    for bad_coords in (
        {},  # missing latitude and longitude
        {"latitude": 26.54},  # missing longitude
        {"latitude": None, "longitude": 88.72},
        {"latitude": True, "longitude": 88.72},
        {"latitude": "26.54", "longitude": 88.72},
        {"latitude": 95.0, "longitude": 88.72},
        {"latitude": -91.0, "longitude": 88.72},
        {"latitude": 26.54, "longitude": 181.0},
        {"latitude": 26.54, "longitude": -181.0},
        {"latitude": float("nan"), "longitude": 88.72},
        {"latitude": 26.54, "longitude": float("inf")},
    ):
        bad_res = parse_open_meteo_payload(
            {**bad_coords, "current": valid_current},
            requested_lat=26.543,
            requested_lng=88.720,
            fetched_at=now,
            max_stale_minutes=180,
        )
        assert bad_res.status == "malformed_response"
        assert bad_res.observation is None
        risk_bad = assess_freshness_risk(
            flower_type=FlowerType.MARIGOLD,
            storage_condition=StorageCondition.SHADED,
            vision=vision_fresh,
            weather_result=bad_res,
        )
        assert risk_bad.freshness_risk == FreshnessRisk.UNCERTAIN
        assert risk_bad.weather_temp_c is None


def test_open_meteo_http_client_handles_timeouts_and_http_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = OpenMeteoWeatherClient("https://api.open-meteo.com/v1/forecast")

    def _raise_timeout(*args: Any, **kwargs: Any) -> Any:
        raise httpx.ReadTimeout("timeout")

    monkeypatch.setattr("httpx.Client.get", _raise_timeout)
    res_to = client.fetch_current(lat=26.54, lng=88.72, timeout_seconds=1.0)
    assert res_to.status == "unavailable_provider_error"

    def _return_500(*args: Any, **kwargs: Any) -> httpx.Response:
        return httpx.Response(status_code=502, text="bad gateway")

    monkeypatch.setattr("httpx.Client.get", _return_500)
    res_502 = client.fetch_current(lat=26.54, lng=88.72, timeout_seconds=1.0)
    assert res_502.status == "unavailable_provider_error"


# ---------------------------------------------------------------------------
# 3. Deterministic ICAR Qualitative Risk Matrix & Anti-Pseudo-Science Guards
# ---------------------------------------------------------------------------


def test_qualitative_risk_rules_and_no_invented_numeric_thresholds() -> None:
    # 1. Refrigerated + fresh + dry or mild outdoor -> lower_risk (outdoor != storage room)
    r_cold = assess_freshness_risk(
        flower_type=FlowerType.MARIGOLD,
        storage_condition=StorageCondition.REFRIGERATED,
        vision=_make_vision_assessment(ObservedCondition.FRESH),
        weather_result=_fresh_weather(temp_c=34.5, rh_pct=78.0, rain_mm=0.0),
    )
    assert r_cold.freshness_risk == FreshnessRisk.LOWER_RISK
    assert r_cold.weather_temp_c == 34.5
    assert r_cold.risk_assumptions_json["research_reference"]["doi"] == ICAR_RESEARCH_REFERENCE["doi"]
    assert r_cold.risk_assumptions_json["weather_source"]["weather_is_outdoor_macro_estimate"] is True
    assert_no_forbidden_claims(r_cold.risk_summary_en)
    assert_no_forbidden_claims(r_cold.risk_summary_bn)

    # 2. Shaded + fresh + dry -> lower_risk; Shaded + fresh + rain -> elevated_risk
    r_shaded_dry = assess_freshness_risk(
        flower_type=FlowerType.MARIGOLD,
        storage_condition=StorageCondition.SHADED,
        vision=_make_vision_assessment(ObservedCondition.FRESH),
        weather_result=_fresh_weather(temp_c=20.9, rh_pct=65.0, rain_mm=0.0),
    )
    assert r_shaded_dry.freshness_risk == FreshnessRisk.LOWER_RISK

    r_shaded_rain = assess_freshness_risk(
        flower_type=FlowerType.MARIGOLD,
        storage_condition=StorageCondition.SHADED,
        vision=_make_vision_assessment(ObservedCondition.FRESH),
        weather_result=_fresh_weather(temp_c=20.9, rh_pct=92.0, rain_mm=4.2),
    )
    assert r_shaded_rain.freshness_risk == FreshnessRisk.ELEVATED_RISK

    # 3. Ambient + fresh -> ALWAYS elevated_risk across 17.7°C and 35.0°C (no magic 29°C cutoff)
    for outdoor_t in (17.7, 27.0, 35.0):
        r_amb = assess_freshness_risk(
            flower_type=FlowerType.MARIGOLD,
            storage_condition=StorageCondition.AMBIENT,
            vision=_make_vision_assessment(ObservedCondition.FRESH),
            weather_result=_fresh_weather(temp_c=outdoor_t, rh_pct=65.0, rain_mm=0.0),
        )
        assert r_amb.freshness_risk == FreshnessRisk.ELEVATED_RISK

    # 4. Visibly wilted / mixed_quality / damaged + fresh weather -> elevated_risk
    for cond in (
        ObservedCondition.VISIBLY_WILTED,
        ObservedCondition.MIXED_QUALITY,
        ObservedCondition.DAMAGED,
    ):
        r_deg = assess_freshness_risk(
            flower_type=FlowerType.ROSE,
            storage_condition=StorageCondition.REFRIGERATED,
            vision=_make_vision_assessment(cond, flower_type=FlowerType.ROSE),
            weather_result=_fresh_weather(),
        )
        assert r_deg.freshness_risk == FreshnessRisk.ELEVATED_RISK


@pytest.mark.parametrize(
    ("vision_cond", "is_flower", "clarity", "weather_res"),
    [
        (
            ObservedCondition.REJECTED,
            False,
            VisionClarity.SUFFICIENT,
            WeatherFetchResult(status="skipped_vision_abstained", coordinate_source="none"),
        ),
        (
            ObservedCondition.UNCERTAIN,
            None,
            VisionClarity.INSUFFICIENT,
            WeatherFetchResult(status="skipped_vision_abstained", coordinate_source="none"),
        ),
        (
            ObservedCondition.FRESH,
            True,
            VisionClarity.SUFFICIENT,
            WeatherFetchResult(status="unavailable_no_location", coordinate_source="none"),
        ),
        (
            ObservedCondition.FRESH,
            True,
            VisionClarity.SUFFICIENT,
            WeatherFetchResult(status="unavailable_provider_error", coordinate_source="lot_coordinates"),
        ),
        (
            ObservedCondition.DAMAGED,
            True,
            VisionClarity.SUFFICIENT,
            WeatherFetchResult(status="unavailable_provider_error", coordinate_source="lot_coordinates"),
        ),
        (
            ObservedCondition.FRESH,
            True,
            VisionClarity.SUFFICIENT,
            WeatherFetchResult(
                status="stale_weather",
                coordinate_source="lot_coordinates",
                observation=WeatherObservation(
                    temperature_c=28.0,
                    humidity_pct=70.0,
                    precipitation_mm=0.0,
                    observed_at=datetime.now(timezone.utc) - timedelta(hours=6),
                    fetched_at=datetime.now(timezone.utc),
                    latitude=22.4,
                    longitude=87.74,
                    timezone_label="UTC",
                ),
            ),
        ),
    ],
)
def test_risk_engine_abstains_on_rejected_uncertain_unavailable_or_stale_evidence(
    vision_cond: ObservedCondition,
    is_flower: bool | None,
    clarity: VisionClarity,
    weather_res: WeatherFetchResult,
) -> None:
    res = assess_freshness_risk(
        flower_type=FlowerType.MARIGOLD,
        storage_condition=StorageCondition.REFRIGERATED,
        vision=_make_vision_assessment(vision_cond, is_flower=is_flower, clarity=clarity),
        weather_result=weather_res,
    )
    assert res.freshness_risk == FreshnessRisk.UNCERTAIN
    assert res.abstained is True
    assert res.weather_temp_c is None
    assert res.weather_humidity_pct is None
    assert res.weather_rain_mm is None
    assert res.risk_assumptions_json["weather_source"]["weather_is_outdoor_macro_estimate"] is True
    assert_no_forbidden_claims(res.risk_summary_en)
    assert_no_forbidden_claims(res.risk_summary_bn)


# ---------------------------------------------------------------------------
# 4. Inspect Endpoint Integration, Lock-Free Weather Call & Buyer Redaction
# ---------------------------------------------------------------------------


def test_inspect_endpoint_persists_br03_risk_and_weather_via_district_lookup(
    client: TestClient,
) -> None:
    _ws, farmer_hdr, buyer_hdr = _setup_demo_tokens(client)
    lot = client.post(
        "/api/harvests",
        json={
            "client_request_id": str(uuid.uuid4()),
            "flower_type": "marigold",
            "total_kg": "100.000",
            "storage_condition": "refrigerated",
            "district": "Jalpaiguri",
            "min_acceptable_price_per_kg": "40.00",
            "fallback_net_per_kg": "15.00",
        },
        headers=farmer_hdr,
    ).json()

    fake_vision = FakeVisionClient(
        {
            "is_flower_harvest": True,
            "image_clarity": "sufficient",
            "detected_flower_type": "marigold",
            "observed_condition": "fresh",
            "visible_cues": ["intact_petals", "vibrant_color"],
        }
    )
    fake_weather = FakeWeatherClient(_fresh_weather(temp_c=17.7, rh_pct=65.0, rain_mm=0.0))
    client.app.dependency_overrides[get_vision_client] = lambda: fake_vision  # type: ignore[union-attr]
    client.app.dependency_overrides[get_weather_client] = lambda: fake_weather  # type: ignore[union-attr]

    r_insp = client.post(
        f"/api/harvests/{lot['id']}/inspect",
        files={"image": ("marigold.jpg", _make_jpeg_bytes(), "image/jpeg")},
        headers=farmer_hdr,
    )
    assert r_insp.status_code == 200
    body = r_insp.json()
    assert fake_weather.call_count == 1
    assert fake_weather.last_coords == pytest.approx((26.543, 88.72))

    assert body["freshness_risk"] == "lower_risk"
    assert body["weather_temp_c"] == 17.7
    assert body["weather_humidity_pct"] == 65.0
    assert body["weather_rain_mm"] == 0.0
    assert body["risk_assumptions"]["research_reference"]["doi"] == "10.56093/ijas.v94i2.142634"
    assert body["risk_assumptions"]["weather_source"]["coordinate_source"] == "district_lookup"

    # Farmer GET persists all BR02 + BR03 fields
    farmer_lot = client.get(f"/api/harvests/{lot['id']}", headers=farmer_hdr).json()
    assert farmer_lot["freshness_risk"] == "lower_risk"
    assert farmer_lot["weather_temp_c"] == 17.7
    assert farmer_lot["risk_assumptions_json"]["weather_source"]["status"] == "ok"

    # Buyer GET still redacts all private pricing, vision, and risk fields
    buyer_lot = client.get(f"/api/harvests/{lot['id']}", headers=buyer_hdr).json()
    assert "freshness_risk" not in buyer_lot
    assert "weather_temp_c" not in buyer_lot
    assert "risk_assumptions_json" not in buyer_lot


def test_weather_call_runs_outside_db_locks_and_aborts_on_concurrent_version_change() -> None:
    """While Open-Meteo is waiting on network I/O outside DB locks, a concurrent order
    succeeds cleanly; when `/inspect` attempts atomic write, it returns 409 without
    overwriting `lot` or losing the order reservation.
    """
    cache_dir = Path(".pytest_cache")
    cache_dir.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=cache_dir) as temp_dir:
        db_path = Path(temp_dir) / "br03_concurrency_wal.db"
        engine = create_db_engine(f"sqlite:///{db_path.as_posix()}")
        init_db(engine)
        try:
            weather_entered = threading.Event()
            allow_weather_finish = threading.Event()

            def _slow_weather_hook() -> None:
                weather_entered.set()
                assert allow_weather_finish.wait(timeout=5.0)

            fake_vision = FakeVisionClient(
                {
                    "is_flower_harvest": True,
                    "image_clarity": "sufficient",
                    "detected_flower_type": "marigold",
                    "observed_condition": "fresh",
                    "visible_cues": ["intact_petals"],
                }
            )
            slow_weather = FakeWeatherClient(
                _fresh_weather(temp_c=22.5, rh_pct=60.0, rain_mm=0.0),
                on_fetch_hook=_slow_weather_hook,
            )
            settings = Settings(
                app_env="test",
                database_url=f"sqlite:///{db_path.as_posix()}",
                session_secret_key=SecretStr(TEST_SESSION_SECRET),
            )
            app = create_app(
                engine=engine,
                settings=settings,
                vision_client=fake_vision,
                weather_client=slow_weather,
            )

            with TestClient(app) as setup_c:
                _ws, farmer_hdr, buyer_hdr = _setup_demo_tokens(setup_c)
                lot = setup_c.post(
                    "/api/harvests",
                    json={
                        "client_request_id": str(uuid.uuid4()),
                        "flower_type": "marigold",
                        "total_kg": "100.000",
                        "storage_condition": "shaded",
                        "lat": 22.4,
                        "lng": 87.74,
                        "min_acceptable_price_per_kg": "40.00",
                        "fallback_net_per_kg": "15.00",
                    },
                    headers=farmer_hdr,
                ).json()
                buyer = setup_c.post(
                    "/api/buyers",
                    json={
                        "name": "BR03 Concurrent Buyer",
                        "buyer_type": "standing_platform",
                        "flower_type": "marigold",
                        "price_per_kg": "65.00",
                        "variable_cost_per_kg": "2.00",
                        "fixed_trip_cost": "50.00",
                        "max_capacity_kg": "80.000",
                        "deadline_at": _future_iso(6),
                        "expires_at": _future_iso(3),
                        "auto_match_authorized": True,
                    },
                    headers=buyer_hdr,
                ).json()

            img_bytes = _make_jpeg_bytes()

            def _run_inspect() -> tuple[int, Any]:
                with TestClient(app) as c_i:
                    r = c_i.post(
                        f"/api/harvests/{lot['id']}/inspect",
                        files={"image": ("f.jpg", img_bytes, "image/jpeg")},
                        headers=farmer_hdr,
                    )
                    return r.status_code, r.json()

            with ThreadPoolExecutor(max_workers=2) as pool:
                fut = pool.submit(_run_inspect)
                assert weather_entered.wait(timeout=5.0)

                # While Open-Meteo is waiting on network, buyer order completes immediately
                with TestClient(app) as c_o:
                    r_ord = c_o.post(
                        "/api/orders",
                        json={
                            "harvest_lot_id": lot["id"],
                            "buyer_id": buyer["id"],
                            "quantity_kg": "30.000",
                        },
                        headers=buyer_hdr,
                    )
                    assert r_ord.status_code == 201

                allow_weather_finish.set()
                insp_code, insp_body = fut.result(timeout=5.0)

            assert insp_code == 409
            assert "lot_version_mismatch" in insp_body["detail"]["reasons"]

            with TestClient(app) as chk_c:
                lot_after = chk_c.get(
                    f"/api/harvests/{lot['id']}", headers=farmer_hdr
                ).json()
                assert lot_after["version"] == 2
                assert Decimal(lot_after["available_kg"]) == Decimal("70.000")
                assert Decimal(lot_after["confirmed_sold_kg"]) == Decimal("30.000")
                assert lot_after["freshness_risk"] is None
                assert lot_after["weather_temp_c"] is None
        finally:
            engine.dispose()
