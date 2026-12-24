"""Open-Meteo live outdoor weather client and coordinate resolver for BR03.

Important scientific distinction:
- Open-Meteo provides outdoor macro-weather context (`temperature_2m`,
  `relative_humidity_2m`, `precipitation`) with observation timestamps.
- It is NEVER treated as an in-room storage sensor measurement.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import math
import re
from typing import Any, Literal, Protocol
import unicodedata

import httpx

from app.db.base import utcnow

WeatherStatus = Literal[
    "ok",
    "skipped_vision_abstained",
    "unavailable_no_location",
    "unavailable_provider_error",
    "malformed_response",
    "coordinate_mismatch",
    "stale_weather",
]
CoordinateSource = Literal["lot_coordinates", "district_lookup", "none"]

# Maximum great-circle distance (km) tolerated between requested coordinates and
# Open-Meteo's snapped NWP model grid cell. Global 0.25° (~28 km) weather grids
# have ~20 km half-diagonal cell spacing plus up to ~1-cell coastal/land-mask snap;
# 50.0 km accepts genuine grid snapping (e.g. 1.15 km observed for Jalpaiguri) while
# rejecting misrouted or cross-region weather responses.
OPEN_METEO_MAX_COORDINATE_DRIFT_KM: float = 50.0
_EARTH_RADIUS_KM: float = 6371.0088

# Deterministic center coordinates for major West Bengal / Bharat floriculture hubs.
_KNOWN_DISTRICT_COORDS: dict[str, tuple[float, float]] = {
    "panskura": (22.397, 87.741),
    "পাঁশকুড়া": (22.397, 87.741),
    "पंशकुरा": (22.397, 87.741),
    "पांशकुरा": (22.397, 87.741),
    "kolaghat": (22.431, 87.871),
    "কোলাঘাট": (22.431, 87.871),
    "कोलाघाट": (22.431, 87.871),
    "purba medinipur": (22.075, 87.775),
    "পূর্ব মেদিনীপুর": (22.075, 87.775),
    "पूर्व मेदिनीपुर": (22.075, 87.775),
    "पुर्बा मेदिनीपुर": (22.075, 87.775),
    "paschim medinipur": (22.426, 87.319),
    "পশ্চিম মেদিনীপুর": (22.426, 87.319),
    "पश्चिम मेदिनीपुर": (22.426, 87.319),
    "jalpaiguri": (26.543, 88.720),
    "জলপাইগুড়ি": (26.543, 88.720),
    "जलपाईगुड़ी": (26.543, 88.720),
    "kalimpong": (27.060, 88.469),
    "কালিম্পং": (27.060, 88.469),
    "कालिम्पोंग": (27.060, 88.469),
    "कलिम्पोंग": (27.060, 88.469),
    "howrah": (22.595, 88.263),
    "হাওড়া": (22.595, 88.263),
    "हावड़ा": (22.595, 88.263),
    "nadia": (23.471, 88.556),
    "নদিয়া": (23.471, 88.556),
    "नदिया": (23.471, 88.556),
    "नदीया": (23.471, 88.556),
    "ranaghat": (23.178, 88.567),
    "রানাঘাট": (23.178, 88.567),
    "राणाघाट": (23.178, 88.567),
    "kolkata": (22.572, 88.363),
    "কলকাতা": (22.572, 88.363),
    "कोलकाता": (22.572, 88.363),
    "siliguri": (26.727, 88.395),
    "শিলিগুড়ি": (26.727, 88.395),
    "सिलीगुड़ी": (26.727, 88.395),
    "malda": (25.011, 88.141),
    "মালদা": (25.011, 88.141),
    "মালদহ": (25.011, 88.141),
    "मालदा": (25.011, 88.141),
    "murshidabad": (24.175, 88.280),
    "মুর্শিদাবাদ": (24.175, 88.280),
    "मुर्शिदाबाद": (24.175, 88.280),
}

_DISTRICT_STOPWORDS = frozenset({"district", "dist", "জেলা", "जिला", "ज़िला"})


@dataclass(frozen=True)
class WeatherObservation:
    """Validated outdoor weather reading from Open-Meteo."""

    temperature_c: float
    humidity_pct: float
    precipitation_mm: float
    observed_at: datetime
    fetched_at: datetime
    latitude: float
    longitude: float
    timezone_label: str


@dataclass(frozen=True)
class WeatherFetchResult:
    """Structured outcome of resolving location and fetching Open-Meteo weather."""

    status: WeatherStatus
    coordinate_source: CoordinateSource
    latitude: float | None = None
    longitude: float | None = None
    observation: WeatherObservation | None = None
    detail: str | None = None


class WeatherClient(Protocol):
    """Protocol for fetching current outdoor weather outside DB locks."""

    def fetch_current(
        self,
        *,
        lat: float,
        lng: float,
        timeout_seconds: float,
        max_stale_minutes: int,
    ) -> WeatherFetchResult:
        """Fetch live outdoor weather for `(lat, lng)` without raising on outage."""


def resolve_lot_coordinates(
    lat: float | None,
    lng: float | None,
    district: str | None,
) -> tuple[float | None, float | None, CoordinateSource]:
    """Resolve coordinates from explicit lot lat/lng or known district center lookup."""
    if lat is not None and lng is not None:
        if math.isfinite(lat) and math.isfinite(lng) and -90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0:
            return float(lat), float(lng), "lot_coordinates"
        return None, None, "none"

    if district:
        normalized = unicodedata.normalize("NFC", district).strip().lower()
        coords = _KNOWN_DISTRICT_COORDS.get(normalized)
        if coords is not None:
            return coords[0], coords[1], "district_lookup"
        cleaned = re.sub(r"[.,;।()]+", " ", normalized)
        tokens = [tok for tok in cleaned.split() if tok not in _DISTRICT_STOPWORDS]
        stripped_district = " ".join(tokens)
        coords = _KNOWN_DISTRICT_COORDS.get(stripped_district)
        if coords is not None:
            return coords[0], coords[1], "district_lookup"

    return None, None, "none"


def _parse_finite_float(val: Any, *, field_name: str, lo: float, hi: float) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"Open-Meteo field {field_name!r} must be numeric")
    f = float(val)
    if not math.isfinite(f) or f < lo or f > hi:
        raise ValueError(f"Open-Meteo field {field_name!r} is out of valid range")
    return f


def _parse_observed_timestamp(
    raw_time: Any,
    utc_offset_seconds: Any,
) -> datetime:
    if not isinstance(raw_time, str) or not raw_time.strip():
        raise ValueError("Open-Meteo current.time must be a non-empty ISO timestamp")
    cleaned = raw_time.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        offset_s = 0
        if isinstance(utc_offset_seconds, int) and not isinstance(utc_offset_seconds, bool):
            offset_s = utc_offset_seconds
        dt = dt.replace(tzinfo=timezone(timedelta(seconds=offset_s)))
    return dt.astimezone(timezone.utc)


def _haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Compute great-circle distance in kilometers between two WGS84 coordinates."""
    phi1 = math.radians(lat1)
    phi2 = math.radians(lat2)
    d_phi = math.radians(lat2 - lat1)
    d_lam = math.radians(lng2 - lng1)
    a = (
        math.sin(d_phi / 2.0) ** 2
        + math.cos(phi1) * math.cos(phi2) * math.sin(d_lam / 2.0) ** 2
    )
    return 2.0 * _EARTH_RADIUS_KM * math.asin(min(1.0, math.sqrt(a)))


def parse_open_meteo_payload(
    payload: Any,
    *,
    requested_lat: float,
    requested_lng: float,
    fetched_at: datetime,
    max_stale_minutes: int,
    max_coordinate_drift_km: float = OPEN_METEO_MAX_COORDINATE_DRIFT_KM,
) -> WeatherFetchResult:
    """Validate Open-Meteo JSON payload, returned coordinates, bounds, and freshness."""
    if not isinstance(payload, dict):
        return WeatherFetchResult(
            status="malformed_response",
            coordinate_source="lot_coordinates",
            latitude=requested_lat,
            longitude=requested_lng,
            detail="Open-Meteo response root is not a JSON object.",
        )

    current = payload.get("current")
    if not isinstance(current, dict):
        return WeatherFetchResult(
            status="malformed_response",
            coordinate_source="lot_coordinates",
            latitude=requested_lat,
            longitude=requested_lng,
            detail="Open-Meteo response missing 'current' object.",
        )

    try:
        temp_c = _parse_finite_float(
            current.get("temperature_2m"),
            field_name="temperature_2m",
            lo=-60.0,
            hi=70.0,
        )
        humidity_pct = _parse_finite_float(
            current.get("relative_humidity_2m"),
            field_name="relative_humidity_2m",
            lo=0.0,
            hi=100.0,
        )
        precip_mm = _parse_finite_float(
            current.get("precipitation"),
            field_name="precipitation",
            lo=0.0,
            hi=2000.0,
        )
        observed_at = _parse_observed_timestamp(
            current.get("time"),
            payload.get("utc_offset_seconds", 0),
        )
        lat_val = _parse_finite_float(
            payload.get("latitude"),
            field_name="latitude",
            lo=-90.0,
            hi=90.0,
        )
        lng_val = _parse_finite_float(
            payload.get("longitude"),
            field_name="longitude",
            lo=-180.0,
            hi=180.0,
        )
    except ValueError as exc:
        return WeatherFetchResult(
            status="malformed_response",
            coordinate_source="lot_coordinates",
            latitude=requested_lat,
            longitude=requested_lng,
            detail=str(exc),
        )

    drift_km = _haversine_km(requested_lat, requested_lng, lat_val, lng_val)
    if drift_km > max_coordinate_drift_km:
        return WeatherFetchResult(
            status="coordinate_mismatch",
            coordinate_source="lot_coordinates",
            latitude=requested_lat,
            longitude=requested_lng,
            observation=None,
            detail=(
                f"Open-Meteo returned coordinates ({lat_val:.5f}, {lng_val:.5f}) are "
                f"{drift_km:.1f} km from requested ({requested_lat:.5f}, {requested_lng:.5f}), "
                f"exceeding {max_coordinate_drift_km:.1f} km weather-grid tolerance."
            ),
        )

    tz_label = str(payload.get("timezone_abbreviation") or payload.get("timezone") or "UTC")
    obs = WeatherObservation(
        temperature_c=round(temp_c, 2),
        humidity_pct=round(humidity_pct, 2),
        precipitation_mm=round(precip_mm, 2),
        observed_at=observed_at,
        fetched_at=fetched_at,
        latitude=round(lat_val, 5),
        longitude=round(lng_val, 5),
        timezone_label=tz_label,
    )

    age = fetched_at - observed_at
    if age > timedelta(minutes=max_stale_minutes) or age < -timedelta(minutes=15):
        return WeatherFetchResult(
            status="stale_weather",
            coordinate_source="lot_coordinates",
            latitude=obs.latitude,
            longitude=obs.longitude,
            observation=obs,
            detail=(
                f"Open-Meteo reading timestamp ({observed_at.isoformat()}) exceeded "
                f"staleness bound ({max_stale_minutes} min)."
            ),
        )

    return WeatherFetchResult(
        status="ok",
        coordinate_source="lot_coordinates",
        latitude=obs.latitude,
        longitude=obs.longitude,
        observation=obs,
    )


class OpenMeteoWeatherClient:
    """Live HTTP client for the keyless Open-Meteo Forecast API."""

    def __init__(self, base_url: str = "https://api.open-meteo.com/v1/forecast") -> None:
        self._base_url = base_url.strip() or "https://api.open-meteo.com/v1/forecast"

    def fetch_current(
        self,
        *,
        lat: float,
        lng: float,
        timeout_seconds: float = 8.0,
        max_stale_minutes: int = 180,
    ) -> WeatherFetchResult:
        fetched_at = utcnow()
        try:
            with httpx.Client(timeout=timeout_seconds) as client:
                resp = client.get(
                    self._base_url,
                    params={
                        "latitude": round(lat, 5),
                        "longitude": round(lng, 5),
                        "current": "temperature_2m,relative_humidity_2m,precipitation",
                        "timezone": "UTC",
                    },
                )
        except (httpx.TimeoutException, httpx.HTTPError):
            return WeatherFetchResult(
                status="unavailable_provider_error",
                coordinate_source="lot_coordinates",
                latitude=lat,
                longitude=lng,
                detail="Open-Meteo request timed out or network connection failed.",
            )

        if resp.status_code != 200:
            return WeatherFetchResult(
                status="unavailable_provider_error",
                coordinate_source="lot_coordinates",
                latitude=lat,
                longitude=lng,
                detail=f"Open-Meteo returned HTTP {resp.status_code}.",
            )

        try:
            payload = resp.json()
        except ValueError:
            return WeatherFetchResult(
                status="malformed_response",
                coordinate_source="lot_coordinates",
                latitude=lat,
                longitude=lng,
                detail="Open-Meteo returned non-JSON payload.",
            )

        return parse_open_meteo_payload(
            payload,
            requested_lat=lat,
            requested_lng=lng,
            fetched_at=fetched_at,
            max_stale_minutes=max_stale_minutes,
        )
