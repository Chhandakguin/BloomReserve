"""Property-based (Hypothesis) and regression tests for P2-05 weather parsing boundary.

Invariants verified across >= 1,000 generated cases:
1. Total-function safety: `parse_open_meteo_payload` never raises an unhandled exception
   on arbitrary JSON-like payloads, huge ints, extreme UTC offsets, boundary timestamps,
   NaN/Inf, booleans, or invalid types.
2. Controlled uncertainty: every malformed or coordinate-mismatched weather payload
   returns `observation=None`, and `assess_freshness_risk` returns `FreshnessRisk.UNCERTAIN`
   with `weather_temp_c = weather_humidity_pct = weather_rain_mm = None`.
3. Valid behavior preservation: well-formed Open-Meteo payloads within coordinate tolerance
   and staleness bounds succeed with `status="ok"` and non-null observations.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from hypothesis import given, settings, strategies as st
import pytest

from app.db.models import (
    FlowerType,
    FreshnessRisk,
    ObservedCondition,
    StorageCondition,
    VisionClarity,
)
from app.risk.assessor import assess_freshness_risk
from app.risk.weather import (
    OpenMeteoWeatherClient,
    WeatherFetchResult,
    parse_open_meteo_payload,
    resolve_lot_coordinates,
)
from app.vision.guard import VisionAssessment

_FETCHED_AT = datetime(2026, 12, 24, 10, 45, 0, tzinfo=timezone.utc)
_REQ_LAT = 26.543
_REQ_LNG = 88.720

_FRESH_VISION = VisionAssessment(
    vision_gate1_is_flower=True,
    vision_gate2_clarity=VisionClarity.SUFFICIENT,
    observed_condition=ObservedCondition.FRESH,
    detected_flower_type=FlowerType.MARIGOLD,
    flower_name_bn="গাঁদা",
    lot_flower_mismatch=False,
    visual_notes_en="Clear fresh marigold blooms.",
    visual_notes_bn="স্পষ্ট ও সতেজ গাঁদা ফুল।",
    abstained=False,
    abstention_reason=None,
    sanitized_cues=["vibrant_color"],
    provider_model="test-vision",
    provider_latency_ms=10.0,
)

# --- Hypothesis Strategies ---

_ADVERSARIAL_SCALARS = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(min_value=-10**500, max_value=10**500),
    st.floats(allow_nan=True, allow_infinity=True),
    st.text(max_size=80),
)

_ARBITRARY_JSON = st.recursive(
    _ADVERSARIAL_SCALARS,
    lambda children: st.one_of(
        st.lists(children, max_size=5),
        st.dictionaries(st.text(max_size=24), children, max_size=6),
    ),
    max_leaves=15,
)

_ADVERSARIAL_TIMESTAMPS = st.one_of(
    st.just("2026-12-24T10:30:00Z"),
    st.just("2026-12-24T16:00:00+05:30"),
    st.just("2026-12-24T10:30"),
    st.just("2026-12-24"),
    st.just("0001-01-01T00:00:00+14:00"),
    st.just("9999-12-31T23:59:59-14:00"),
    st.just("0001-01-01T00:00:00"),
    st.just("9999-12-31T23:59:59"),
    st.just("2026-02-30T10:00:00Z"),
    st.just("2026-12-24T25:99:99Z"),
    st.just("2026-12-24T10:00:00+23:59"),
    st.just("2026-12-24T10:00:00-23:59"),
    st.just("not-a-timestamp"),
    st.just(""),
    st.text(max_size=90),
    st.none(),
    st.booleans(),
    st.integers(min_value=-10**20, max_value=10**20),
    st.dictionaries(st.text(max_size=5), st.integers(), max_size=2),
)

_ADVERSARIAL_UTC_OFFSETS = st.one_of(
    st.none(),
    st.just(0),
    st.just(19800),
    st.just(-43200),
    st.just(50400),
    st.just(-43201),
    st.just(50401),
    st.just(86400),
    st.just(-86400),
    st.integers(min_value=-10**30, max_value=10**30),
    st.floats(allow_nan=True, allow_infinity=True),
    st.booleans(),
    st.text(max_size=20),
    st.lists(st.integers(), max_size=2),
)

_ADVERSARIAL_NUMBERS = st.one_of(
    st.floats(min_value=-100.0, max_value=200.0, allow_nan=False, allow_infinity=False),
    st.floats(allow_nan=True, allow_infinity=True),
    st.integers(min_value=-10**450, max_value=10**450),
    st.booleans(),
    st.none(),
    st.text(max_size=20),
    st.lists(st.integers(), max_size=2),
)

_STRUCTURED_ADVERSARIAL_PAYLOAD = st.fixed_dictionaries(
    {
        "latitude": _ADVERSARIAL_NUMBERS,
        "longitude": _ADVERSARIAL_NUMBERS,
        "utc_offset_seconds": _ADVERSARIAL_UTC_OFFSETS,
        "timezone_abbreviation": st.one_of(
            st.none(),
            st.just("UTC"),
            st.just("IST"),
            st.text(max_size=100),
            st.booleans(),
            st.integers(),
            st.dictionaries(st.text(max_size=5), st.text(max_size=5), max_size=2),
        ),
        "current": st.one_of(
            st.fixed_dictionaries(
                {
                    "time": _ADVERSARIAL_TIMESTAMPS,
                    "temperature_2m": _ADVERSARIAL_NUMBERS,
                    "relative_humidity_2m": _ADVERSARIAL_NUMBERS,
                    "precipitation": _ADVERSARIAL_NUMBERS,
                }
            ),
            _ADVERSARIAL_SCALARS,
        ),
    }
)


def _make_valid_payload(time_str: str, *, tz_label: str = "UTC") -> dict[str, Any]:
    return {
        "latitude": _REQ_LAT,
        "longitude": _REQ_LNG,
        "timezone_abbreviation": tz_label,
        "current": {
            "time": time_str,
            "temperature_2m": 21.0,
            "relative_humidity_2m": 65.0,
            "precipitation": 0.0,
        },
    }


def _assert_malformed_and_uncertain(result: WeatherFetchResult) -> None:
    """Unconditionally assert malformed rejection and uncertain null-metric risk."""
    assert result.status == "malformed_response"
    assert result.observation is None
    assessment = assess_freshness_risk(
        flower_type=FlowerType.MARIGOLD,
        storage_condition=StorageCondition.REFRIGERATED,
        vision=_FRESH_VISION,
        weather_result=result,
    )
    assert assessment.freshness_risk == FreshnessRisk.UNCERTAIN
    assert assessment.abstained is True
    assert assessment.weather_temp_c is None
    assert assessment.weather_humidity_pct is None
    assert assessment.weather_rain_mm is None


def _assert_valid_and_lower_risk(
    result: WeatherFetchResult,
    *,
    expected_observed_utc: datetime,
    expected_temp_c: float = 21.0,
    expected_humidity_pct: float = 65.0,
    expected_rain_mm: float = 0.0,
) -> None:
    """Unconditionally assert valid weather parsing and non-abstained lower risk."""
    assert result.status == "ok"
    assert result.observation is not None
    assert result.observation.observed_at == expected_observed_utc
    assert result.observation.temperature_c == expected_temp_c
    assert result.observation.humidity_pct == expected_humidity_pct
    assert result.observation.precipitation_mm == expected_rain_mm
    assessment = assess_freshness_risk(
        flower_type=FlowerType.MARIGOLD,
        storage_condition=StorageCondition.REFRIGERATED,
        vision=_FRESH_VISION,
        weather_result=result,
    )
    assert assessment.freshness_risk == FreshnessRisk.LOWER_RISK
    assert assessment.abstained is False
    assert assessment.weather_temp_c == expected_temp_c
    assert assessment.weather_humidity_pct == expected_humidity_pct
    assert assessment.weather_rain_mm == expected_rain_mm


def _assert_weather_invariants(result: WeatherFetchResult) -> None:
    assert isinstance(result, WeatherFetchResult)
    assert result.status in {
        "ok",
        "malformed_response",
        "coordinate_mismatch",
        "stale_weather",
    }
    if result.status in {"malformed_response", "coordinate_mismatch"}:
        assert result.observation is None

    assessment = assess_freshness_risk(
        flower_type=FlowerType.MARIGOLD,
        storage_condition=StorageCondition.REFRIGERATED,
        vision=_FRESH_VISION,
        weather_result=result,
    )
    if result.status != "ok":
        assert assessment.freshness_risk == FreshnessRisk.UNCERTAIN
        assert assessment.abstained is True
        assert assessment.weather_temp_c is None
        assert assessment.weather_humidity_pct is None
        assert assessment.weather_rain_mm is None
    else:
        assert result.observation is not None
        assert assessment.abstained is False
        assert assessment.weather_temp_c == result.observation.temperature_c
        assert assessment.weather_humidity_pct == result.observation.humidity_pct
        assert assessment.weather_rain_mm == result.observation.precipitation_mm


# --- Property-Based Tests (1,200 generated cases total) ---


@settings(max_examples=400, deadline=None)
@given(payload=_ARBITRARY_JSON)
def test_property_arbitrary_json_payloads_never_crash_and_abstain(payload: Any) -> None:
    result = parse_open_meteo_payload(
        payload,
        requested_lat=_REQ_LAT,
        requested_lng=_REQ_LNG,
        fetched_at=_FETCHED_AT,
        max_stale_minutes=180,
    )
    _assert_weather_invariants(result)


@settings(max_examples=400, deadline=None)
@given(payload=_STRUCTURED_ADVERSARIAL_PAYLOAD)
def test_property_structured_malformed_weather_fields(payload: dict[str, Any]) -> None:
    result = parse_open_meteo_payload(
        payload,
        requested_lat=_REQ_LAT,
        requested_lng=_REQ_LNG,
        fetched_at=_FETCHED_AT,
        max_stale_minutes=180,
    )
    _assert_weather_invariants(result)


@settings(max_examples=250, deadline=None)
@given(
    temp_c=st.floats(min_value=-60.0, max_value=70.0, allow_nan=False, allow_infinity=False),
    humidity_pct=st.floats(min_value=0.0, max_value=100.0, allow_nan=False, allow_infinity=False),
    precip_mm=st.floats(min_value=0.0, max_value=2000.0, allow_nan=False, allow_infinity=False),
    d_lat=st.floats(min_value=-0.15, max_value=0.15, allow_nan=False, allow_infinity=False),
    d_lng=st.floats(min_value=-0.15, max_value=0.15, allow_nan=False, allow_infinity=False),
    age_minutes=st.integers(min_value=0, max_value=120),
    offset_hours=st.integers(min_value=-12, max_value=14),
    use_explicit_z=st.booleans(),
)
def test_property_valid_open_meteo_payloads_succeed_within_tolerance(
    temp_c: float,
    humidity_pct: float,
    precip_mm: float,
    d_lat: float,
    d_lng: float,
    age_minutes: int,
    offset_hours: int,
    use_explicit_z: bool,
) -> None:
    observed_utc = _FETCHED_AT - timedelta(minutes=age_minutes)
    offset_s = offset_hours * 3600
    if use_explicit_z:
        time_str = observed_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    else:
        local_dt = observed_utc.astimezone(timezone(timedelta(seconds=offset_s)))
        time_str = local_dt.strftime("%Y-%m-%dT%H:%M:%S")

    payload = {
        "latitude": _REQ_LAT + d_lat,
        "longitude": _REQ_LNG + d_lng,
        "utc_offset_seconds": offset_s,
        "timezone_abbreviation": "UTC" if use_explicit_z else f"UTC{offset_hours:+d}",
        "current": {
            "time": time_str,
            "temperature_2m": temp_c,
            "relative_humidity_2m": humidity_pct,
            "precipitation": precip_mm,
        },
    }
    result = parse_open_meteo_payload(
        payload,
        requested_lat=_REQ_LAT,
        requested_lng=_REQ_LNG,
        fetched_at=_FETCHED_AT,
        max_stale_minutes=180,
    )
    assert result.status == "ok"
    assert result.observation is not None
    assert result.observation.temperature_c == round(temp_c, 2)
    assert result.observation.humidity_pct == round(humidity_pct, 2)
    assert result.observation.precipitation_mm == round(precip_mm, 2)
    _assert_weather_invariants(result)


@settings(max_examples=400, deadline=None)
@given(
    invalid_kind=st.sampled_from(
        ["bad_mm_no_ss", "bad_mm_valid_ss", "valid_mm_bad_ss", "bad_mm_bad_ss"]
    ),
    sign=st.sampled_from(["+", "-"]),
    tz_hh=st.integers(min_value=0, max_value=14),
    valid_mm=st.integers(min_value=0, max_value=59),
    invalid_mm=st.integers(min_value=60, max_value=99),
    valid_ss=st.integers(min_value=0, max_value=59),
    invalid_ss=st.integers(min_value=60, max_value=99),
)
def test_property_invalid_tz_offset_components_always_rejected(
    invalid_kind: str,
    sign: str,
    tz_hh: int,
    valid_mm: int,
    invalid_mm: int,
    valid_ss: int,
    invalid_ss: int,
) -> None:
    if invalid_kind == "bad_mm_no_ss":
        offset_str = f"{sign}{tz_hh:02d}:{invalid_mm:02d}"
        effective_mm, effective_ss = invalid_mm, 0
    elif invalid_kind == "bad_mm_valid_ss":
        offset_str = f"{sign}{tz_hh:02d}:{invalid_mm:02d}:{valid_ss:02d}"
        effective_mm, effective_ss = invalid_mm, valid_ss
    elif invalid_kind == "valid_mm_bad_ss":
        offset_str = f"{sign}{tz_hh:02d}:{valid_mm:02d}:{invalid_ss:02d}"
        effective_mm, effective_ss = valid_mm, invalid_ss
    else:
        offset_str = f"{sign}{tz_hh:02d}:{invalid_mm:02d}:{invalid_ss:02d}"
        effective_mm, effective_ss = invalid_mm, invalid_ss

    # Place local wall-clock time so that if `fromisoformat` silently carried minutes/seconds
    # into UTC, the resulting observation would look fresh (15 min old) and falsely succeed.
    delta_s = (1 if sign == "+" else -1) * (
        tz_hh * 3600 + effective_mm * 60 + effective_ss
    )
    local_dt = _FETCHED_AT - timedelta(minutes=15) + timedelta(seconds=delta_s)
    time_str = f"{local_dt.strftime('%Y-%m-%dT%H:%M:%S')}{offset_str}"

    result = parse_open_meteo_payload(
        _make_valid_payload(time_str),
        requested_lat=_REQ_LAT,
        requested_lng=_REQ_LNG,
        fetched_at=_FETCHED_AT,
        max_stale_minutes=180,
    )
    _assert_malformed_and_uncertain(result)


@settings(max_examples=200, deadline=None)
@given(
    signed_offset_s=st.integers(min_value=-12 * 3600, max_value=14 * 3600),
    omit_seconds_when_zero=st.booleans(),
    age_minutes=st.integers(min_value=0, max_value=120),
)
def test_property_valid_tz_offset_components_accepted(
    signed_offset_s: int,
    omit_seconds_when_zero: bool,
    age_minutes: int,
) -> None:
    sign = "-" if signed_offset_s < 0 else "+"
    abs_offset = abs(signed_offset_s)
    tz_hh, rem = divmod(abs_offset, 3600)
    tz_mm, tz_ss = divmod(rem, 60)

    observed_utc = _FETCHED_AT - timedelta(minutes=age_minutes)
    local_dt = observed_utc.astimezone(timezone(timedelta(seconds=signed_offset_s)))
    offset_str = (
        f"{sign}{tz_hh:02d}:{tz_mm:02d}"
        if (tz_ss == 0 and omit_seconds_when_zero)
        else f"{sign}{tz_hh:02d}:{tz_mm:02d}:{tz_ss:02d}"
    )
    time_str = f"{local_dt.strftime('%Y-%m-%dT%H:%M:%S')}{offset_str}"

    result = parse_open_meteo_payload(
        _make_valid_payload(time_str),
        requested_lat=_REQ_LAT,
        requested_lng=_REQ_LNG,
        fetched_at=_FETCHED_AT,
        max_stale_minutes=180,
    )
    _assert_valid_and_lower_risk(result, expected_observed_utc=observed_utc)


@settings(max_examples=150, deadline=None)
@given(
    lat=_ADVERSARIAL_NUMBERS,
    lng=_ADVERSARIAL_NUMBERS,
    district=st.one_of(st.none(), st.text(max_size=40), st.integers(), st.booleans()),
)
def test_property_resolve_lot_coordinates_never_crashes(
    lat: Any, lng: Any, district: Any
) -> None:
    res_lat, res_lng, source = resolve_lot_coordinates(lat, lng, district)
    assert source in {"lot_coordinates", "district_lookup", "none"}
    if source == "none":
        assert res_lat is None and res_lng is None
    else:
        assert isinstance(res_lat, float) and -90.0 <= res_lat <= 90.0
        assert isinstance(res_lng, float) and -180.0 <= res_lng <= 180.0


# --- Explicit Regression Examples ---


@pytest.mark.parametrize(
    "mutated_payload",
    [
        # Huge integer overflow in numeric fields (json.loads produces arbitrary-precision Python int)
        {
            "latitude": 10**400,
            "longitude": _REQ_LNG,
            "current": {
                "time": "2026-12-24T10:30:00Z",
                "temperature_2m": 21.0,
                "relative_humidity_2m": 65.0,
                "precipitation": 0.0,
            },
        },
        {
            "latitude": _REQ_LAT,
            "longitude": _REQ_LNG,
            "current": {
                "time": "2026-12-24T10:30:00Z",
                "temperature_2m": 10**400,
                "relative_humidity_2m": 65.0,
                "precipitation": 0.0,
            },
        },
        # Extreme utc_offset_seconds causing timedelta OverflowError or timezone ValueError
        {
            "latitude": _REQ_LAT,
            "longitude": _REQ_LNG,
            "utc_offset_seconds": 10**18,
            "current": {
                "time": "2026-12-24T10:30:00",
                "temperature_2m": 21.0,
                "relative_humidity_2m": 65.0,
                "precipitation": 0.0,
            },
        },
        {
            "latitude": _REQ_LAT,
            "longitude": _REQ_LNG,
            "utc_offset_seconds": 86400,
            "current": {
                "time": "2026-12-24T10:30:00",
                "temperature_2m": 21.0,
                "relative_humidity_2m": 65.0,
                "precipitation": 0.0,
            },
        },
        {
            "latitude": _REQ_LAT,
            "longitude": _REQ_LNG,
            "utc_offset_seconds": 50401,
            "current": {
                "time": "2026-12-24T10:30:00",
                "temperature_2m": 21.0,
                "relative_humidity_2m": 65.0,
                "precipitation": 0.0,
            },
        },
        # Invalid utc_offset_seconds types (must NOT silently default to 0)
        {
            "latitude": _REQ_LAT,
            "longitude": _REQ_LNG,
            "utc_offset_seconds": True,
            "current": {
                "time": "2026-12-24T10:30:00",
                "temperature_2m": 21.0,
                "relative_humidity_2m": 65.0,
                "precipitation": 0.0,
            },
        },
        {
            "latitude": _REQ_LAT,
            "longitude": _REQ_LNG,
            "utc_offset_seconds": "19800",
            "current": {
                "time": "2026-12-24T10:30:00",
                "temperature_2m": 21.0,
                "relative_humidity_2m": 65.0,
                "precipitation": 0.0,
            },
        },
        # Boundary UTC conversion OverflowError near datetime.min / datetime.max
        {
            "latitude": _REQ_LAT,
            "longitude": _REQ_LNG,
            "current": {
                "time": "0001-01-01T00:00:00+14:00",
                "temperature_2m": 21.0,
                "relative_humidity_2m": 65.0,
                "precipitation": 0.0,
            },
        },
        {
            "latitude": _REQ_LAT,
            "longitude": _REQ_LNG,
            "current": {
                "time": "9999-12-31T23:59:59-14:00",
                "temperature_2m": 21.0,
                "relative_humidity_2m": 65.0,
                "precipitation": 0.0,
            },
        },
        {
            "latitude": _REQ_LAT,
            "longitude": _REQ_LNG,
            "utc_offset_seconds": 50400,
            "current": {
                "time": "0001-01-01T00:00:00",
                "temperature_2m": 21.0,
                "relative_humidity_2m": 65.0,
                "precipitation": 0.0,
            },
        },
        # Date-only string without time component
        {
            "latitude": _REQ_LAT,
            "longitude": _REQ_LNG,
            "current": {
                "time": "2026-12-24",
                "temperature_2m": 21.0,
                "relative_humidity_2m": 65.0,
                "precipitation": 0.0,
            },
        },
        # Embedded ISO offset outside IANA bounds
        {
            "latitude": _REQ_LAT,
            "longitude": _REQ_LNG,
            "current": {
                "time": "2026-12-24T10:30:00+23:00",
                "temperature_2m": 21.0,
                "relative_humidity_2m": 65.0,
                "precipitation": 0.0,
            },
        },
        # Malformed timezone_abbreviation / timezone types
        {
            "latitude": _REQ_LAT,
            "longitude": _REQ_LNG,
            "timezone_abbreviation": {"bad": "object"},
            "current": {
                "time": "2026-12-24T10:30:00Z",
                "temperature_2m": 21.0,
                "relative_humidity_2m": 65.0,
                "precipitation": 0.0,
            },
        },
        {
            "latitude": _REQ_LAT,
            "longitude": _REQ_LNG,
            "timezone": "X" * 100,
            "current": {
                "time": "2026-12-24T10:30:00Z",
                "temperature_2m": 21.0,
                "relative_humidity_2m": 65.0,
                "precipitation": 0.0,
            },
        },
    ],
)
def test_explicit_malformed_weather_regressions_return_controlled_uncertainty(
    mutated_payload: dict[str, Any],
) -> None:
    result = parse_open_meteo_payload(
        mutated_payload,
        requested_lat=_REQ_LAT,
        requested_lng=_REQ_LNG,
        fetched_at=_FETCHED_AT,
        max_stale_minutes=180,
    )
    _assert_malformed_and_uncertain(result)


@pytest.mark.parametrize(
    "bad_timestamp",
    [
        # Invalid offset minutes (silently carried into hours by Python fromisoformat)
        "2026-12-24T11:30:00+00:60",
        "2026-12-24T16:30:00+05:60",
        "2026-12-24T17:09:00+05:99",
        "2026-12-24T09:30:00-00:60",
        "2026-12-24T08:30:00-01:60",
        "2026-12-24T16:30:00+05:60:00",
        # Invalid offset seconds (silently carried into minutes by Python fromisoformat)
        "2026-12-24T10:31:00+00:00:60",
        "2026-12-24T10:31:39+00:00:99",
        "2026-12-24T16:01:00+05:30:60",
        "2026-12-24T04:59:00-05:30:60",
        # Out-of-bounds total UTC offset (outside UTC-12:00..UTC+14:00)
        "2026-12-25T00:30:01+14:00:01",
        "2026-12-23T22:29:59-12:00:01",
        "2026-12-25T00:31:00+14:01",
        "2026-12-23T22:29:00-12:01",
        # Non-ASCII digits in timezone offset
        "2026-12-24T16:00:00+٠٥:٣٠",
    ],
)
def test_explicit_invalid_timezone_offset_components_rejected(bad_timestamp: str) -> None:
    result = parse_open_meteo_payload(
        _make_valid_payload(bad_timestamp),
        requested_lat=_REQ_LAT,
        requested_lng=_REQ_LNG,
        fetched_at=_FETCHED_AT,
        max_stale_minutes=180,
    )
    _assert_malformed_and_uncertain(result)


@pytest.mark.parametrize(
    ("valid_timestamp", "tz_label", "expected_utc"),
    [
        # Explicit valid +05:30 IST control
        (
            "2026-12-24T16:00:00+05:30",
            "IST",
            datetime(2026, 12, 24, 10, 30, 0, tzinfo=timezone.utc),
        ),
        (
            "2026-12-24T16:00:00+05:30:00",
            "IST",
            datetime(2026, 12, 24, 10, 30, 0, tzinfo=timezone.utc),
        ),
        (
            "2026-12-24T11:29:59+00:59:59",
            "UTC",
            datetime(2026, 12, 24, 10, 30, 0, tzinfo=timezone.utc),
        ),
        (
            "2026-12-24T10:30:00Z",
            "UTC",
            datetime(2026, 12, 24, 10, 30, 0, tzinfo=timezone.utc),
        ),
        (
            "2026-12-24T10:30:00-00:00",
            "UTC",
            datetime(2026, 12, 24, 10, 30, 0, tzinfo=timezone.utc),
        ),
        (
            "2026-12-25T00:30:00+14:00",
            "UTC+14",
            datetime(2026, 12, 24, 10, 30, 0, tzinfo=timezone.utc),
        ),
        (
            "2026-12-23T22:30:00-12:00",
            "UTC-12",
            datetime(2026, 12, 24, 10, 30, 0, tzinfo=timezone.utc),
        ),
    ],
)
def test_explicit_valid_timezone_offset_controls_accepted(
    valid_timestamp: str,
    tz_label: str,
    expected_utc: datetime,
) -> None:
    result = parse_open_meteo_payload(
        _make_valid_payload(valid_timestamp, tz_label=tz_label),
        requested_lat=_REQ_LAT,
        requested_lng=_REQ_LNG,
        fetched_at=_FETCHED_AT,
        max_stale_minutes=180,
    )
    _assert_valid_and_lower_risk(result, expected_observed_utc=expected_utc)


def test_open_meteo_client_rejects_invalid_requested_coordinates_without_http_call() -> None:
    client = OpenMeteoWeatherClient(base_url="http://127.0.0.1:1/unreachable")
    for bad_lat, bad_lng in [
        (10**400, 88.72),
        (float("nan"), 88.72),
        (True, 88.72),
        (95.0, 88.72),
    ]:
        res = client.fetch_current(lat=bad_lat, lng=bad_lng, timeout_seconds=1.0)  # type: ignore[arg-type]
        assert res.status == "unavailable_no_location"
        assert res.observation is None
