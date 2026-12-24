"""Regression tests for P2-06: shared aggregate provider rate limits & deadline-aware pacing.

Covers:
1. Workspace rotation across freshly minted demo sessions cannot bypass aggregate Vision or Voice limits.
2. Concurrent multi-workspace bursts strictly obey `global_max_requests` with zero over-admission.
3. Provider pacing wait time is strictly deducted from the request deadline for both Gnani STT and TTS,
   failing fast without sleeping or reserving a slot when pacing exhausts remaining budget.
4. Bounded retries, Sarvam STT fallback, and text-only TTS fallback remain preserved.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import io
import json
from typing import Any
import uuid
import wave

from fastapi.testclient import TestClient
import httpx
from PIL import Image
import pytest

from app.config import Settings
from app.db.session import create_db_engine
from app.main import create_app
from app.risk import WeatherFetchResult, WeatherObservation
from app.vision import SlidingWindowRateLimiter, VisionRateLimitExceededError
from app.voice import (
    GnaniVoiceClient,
    ProviderPacer,
    STTResult,
    TTSResult,
    VoiceProviderUnavailableError,
    extract_harvest_from_audio,
    validate_and_normalize_audio,
)


def _make_wav_bytes(duration_sec: float = 0.5, sample_rate: int = 8000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x01\x00" * int(round(duration_sec * sample_rate)))
    return buf.getvalue()


def _make_jpeg_bytes() -> bytes:
    img = Image.new("RGB", (128, 128), color=(255, 190, 20))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _make_mp3_tts_bytes() -> bytes:
    return b"ID3\x03\x00\x00\x00\x00\x00\x00" + bytes([0xFF, 0xFB, 0x90, 0x00]) + b"\x00" * 32


def test_workspace_rotation_cannot_bypass_shared_vision_and_voice_limits() -> None:
    vision_calls = [0]
    stt_calls = [0]
    tts_calls = [0]

    class FakeVision:
        def inspect_image_json(self, *args: Any, **kwargs: Any) -> tuple[str, float]:
            vision_calls[0] += 1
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
                10.0,
            )

    class FakeWeather:
        def fetch_current(self, *, lat: float, lng: float, **kwargs: Any) -> WeatherFetchResult:
            now = datetime.now(timezone.utc)
            return WeatherFetchResult(
                status="ok",
                coordinate_source="district_lookup",
                latitude=lat,
                longitude=lng,
                observation=WeatherObservation(
                    temperature_c=22.0,
                    humidity_pct=60.0,
                    precipitation_mm=0.0,
                    observed_at=now,
                    fetched_at=now,
                    latitude=lat,
                    longitude=lng,
                    timezone_label="UTC",
                ),
            )

    class FakeSTT:
        def transcribe(self, *args: Any, **kwargs: Any) -> STTResult:
            stt_calls[0] += 1
            return STTResult(
                transcript="একশো কেজি গাঁদা ফুল আছে ছায়ায় চল্লিশ টাকা জলপাইগুড়ি",
                detected_language_code="bn-IN",
                provider_name="gnani_prisma_v3",
                provider_model="prisma-v3.0",
                latency_ms=10.0,
            )

    class FakeExt:
        def extract_draft(self, *args: Any, **kwargs: Any) -> tuple[dict[str, Any], float, str]:
            return (
                {
                    "flower_type": "marigold",
                    "total_kg": 100,
                    "quantity_unit_mentioned": True,
                    "storage_condition": "shaded",
                    "district": "Jalpaiguri",
                    "min_acceptable_price_per_kg": 40,
                    "fallback_net_per_kg": None,
                    "detected_language": "bn",
                    "missing_or_unresolved_fields": [],
                    "ambiguity_flags": [],
                    "clarification_prompt_bn": None,
                },
                10.0,
                "openai/gpt-oss-20b",
            )

    class FakeTTS:
        def synthesize_speech(self, *args: Any, **kwargs: Any) -> TTSResult:
            tts_calls[0] += 1
            return TTSResult(
                audio_bytes=_make_mp3_tts_bytes(),
                mime_type="audio/mpeg",
                container="mp3",
                provider_name="gnani_timbre_v3",
                provider_model="timbre-v3.0",
                voice="Shivani",
                latency_ms=10.0,
            )

    engine = create_db_engine("sqlite:///:memory:")
    settings = Settings(
        app_env="test",
        database_url="sqlite:///:memory:",
        vision_rate_limit_per_minute=5,
        vision_global_rate_limit_per_minute=2,
        voice_rate_limit_per_minute=5,
        voice_global_rate_limit_per_minute=2,
    )
    app = create_app(
        engine=engine,
        settings=settings,
        vision_client=FakeVision(),
        weather_client=FakeWeather(),
        stt_primary_client=FakeSTT(),
        stt_fallback_client=None,
        voice_extraction_client=FakeExt(),
        tts_client=FakeTTS(),
    )

    with TestClient(app) as client:
        # Rotate through 3 fresh demo workspaces for Vision -> 3rd hits shared 429!
        jpg = _make_jpeg_bytes()
        for idx in range(3):
            sess = client.post("/api/sessions/demo", json={"role": "farmer"}).json()
            fh = {"Authorization": f"Bearer {sess['access_token']}"}
            client.cookies.clear()
            lot = client.post(
                "/api/harvests",
                headers=fh,
                json={
                    "client_request_id": str(uuid.uuid4()),
                    "flower_type": "marigold",
                    "total_kg": "20.000",
                    "storage_condition": "shaded",
                    "district": "Jalpaiguri",
                    "min_acceptable_price_per_kg": "30.00",
                },
            ).json()
            r = client.post(
                f"/api/harvests/{lot['id']}/inspect",
                headers=fh,
                files={"image": ("flower.jpg", jpg, "image/jpeg")},
            )
            if idx < 2:
                assert r.status_code == 200
            else:
                assert r.status_code == 429
                assert int(r.headers["retry-after"]) >= 1
        assert vision_calls[0] == 2

        # Rotate through 3 fresh demo workspaces across Voice STT + TTS -> 3rd hits shared 429!
        wav = _make_wav_bytes()
        s1 = client.post("/api/sessions/demo", json={"role": "farmer"}).json()
        client.cookies.clear()
        r_v1 = client.post(
            "/api/voice/stt-extract",
            headers={"Authorization": f"Bearer {s1['access_token']}"},
            files={"audio": ("clip.wav", wav, "audio/wav")},
            data={"include_tts_confirmation": "false"},
        )
        assert r_v1.status_code == 200

        s2 = client.post("/api/sessions/demo", json={"role": "farmer"}).json()
        client.cookies.clear()
        r_v2 = client.post(
            "/api/voice/tts",
            headers={"Authorization": f"Bearer {s2['access_token']}"},
            json={"text": "খসড়া তৈরি হয়েছে", "language": "bn-IN"},
        )
        assert r_v2.status_code == 200

        s3 = client.post("/api/sessions/demo", json={"role": "farmer"}).json()
        client.cookies.clear()
        r_v3 = client.post(
            "/api/voice/stt-extract",
            headers={"Authorization": f"Bearer {s3['access_token']}"},
            files={"audio": ("clip.wav", wav, "audio/wav")},
            data={"include_tts_confirmation": "false"},
        )
        assert r_v3.status_code == 429
        assert int(r_v3.headers["retry-after"]) >= 1
        assert stt_calls[0] == 1
        assert tts_calls[0] == 1

    engine.dispose()


def test_concurrent_multi_workspace_burst_respects_exact_aggregate_limit() -> None:
    limiter = SlidingWindowRateLimiter(window_seconds=60.0)
    workspaces = [uuid.uuid4() for _ in range(12)]

    def _hit(ws_id: uuid.UUID) -> bool:
        try:
            limiter.check_and_record(ws_id, max_requests=5, global_max_requests=4)
            return True
        except VisionRateLimitExceededError:
            return False

    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(_hit, workspaces))

    assert sum(results) == 4
    assert results.count(False) == 8


def test_pacing_wait_is_deducted_from_request_deadline_and_preserves_fallbacks() -> None:
    now = [100.0]
    sleeps: list[float] = []
    seen_timeouts: list[float] = []

    def fake_clock() -> float:
        return now[0]

    def fake_sleep(sec: float) -> None:
        sleeps.append(round(sec, 3))
        now[0] += sec

    # Pre-load pacer so next slot is 3.5s in the future.
    pacer = ProviderPacer(min_interval_seconds=3.5, clock=fake_clock, sleep_fn=fake_sleep)
    pacer.wait_turn(timeout_seconds=10.0)  # schedules next at 103.5 without sleeping
    assert sleeps == []

    def handler(request: httpx.Request) -> httpx.Response:
        # Capture actual httpx read timeout assigned to this call!
        timeout_ext = request.extensions.get("timeout", {})
        if isinstance(timeout_ext, dict) and "read" in timeout_ext:
            seen_timeouts.append(float(timeout_ext["read"]))
        if request.url.path == "/api/v1/tts/inference":
            return httpx.Response(200, content=_make_mp3_tts_bytes(), headers={"content-type": "audio/mpeg"})
        return httpx.Response(
            200,
            json={"success": True, "transcript": "একশো কেজি গাঁদা ফুল আছে", "detected_language_code": "bn-IN"},
        )

    gnani = GnaniVoiceClient(
        api_key="test-key-p206",
        pacer=pacer,
        transport=httpx.MockTransport(handler),
        clock=fake_clock,
    )

    # 1. TTS with 5.0s budget when pacer waits 3.5s -> HTTP timeout MUST be ~1.5s (5.0 - 3.5), not 5.0s!
    tts_res = gnani.synthesize_speech("খসড়া তৈরি হয়েছে", timeout_seconds=5.0)
    assert tts_res.mime_type == "audio/mpeg"
    assert sleeps == [3.5]
    assert seen_timeouts[-1] == pytest.approx(1.5, abs=0.05)

    # 2. Now pacer's next slot is at 107.0 (3.5s away from 103.5).
    #    A transcribe() call with only 3.0s budget MUST fail fast WITHOUT sleeping or reserving a slot!
    audio = validate_and_normalize_audio(_make_wav_bytes())
    with pytest.raises(VoiceProviderUnavailableError, match="budget exhausted"):
        gnani.transcribe(audio, timeout_seconds=3.0)
    assert sleeps == [3.5]  # zero additional sleep!

    # 3. Inside extract_harvest_from_audio(), pacing exhaustion on primary Gnani triggers Sarvam fallback
    #    cleanly, and TTS pacing exhaustion degrades cleanly to text-only fallback!
    class FakeSarvam:
        def transcribe(self, *args: Any, **kwargs: Any) -> STTResult:
            return STTResult(
                transcript="একশো কেজি গাঁদা ফুল ছায়ায় চল্লিশ টাকা জলপাইগুড়ি",
                detected_language_code="bn-IN",
                provider_name="sarvam_saaras_v4",
                provider_model="saaras:v4",
                latency_ms=50.0,
            )

    class FakeExt:
        def extract_draft(self, *args: Any, **kwargs: Any) -> tuple[dict[str, Any], float, str]:
            return (
                {
                    "flower_type": "marigold",
                    "total_kg": 100,
                    "quantity_unit_mentioned": True,
                    "storage_condition": "shaded",
                    "district": "Jalpaiguri",
                    "min_acceptable_price_per_kg": 40,
                    "fallback_net_per_kg": None,
                    "detected_language": "bn",
                    "missing_or_unresolved_fields": [],
                    "ambiguity_flags": [],
                    "clarification_prompt_bn": None,
                },
                20.0,
                "openai/gpt-oss-20b",
            )

    assessment = extract_harvest_from_audio(
        audio,
        stt_primary=gnani,
        stt_fallback=FakeSarvam(),
        extraction_client=FakeExt(),
        tts_client=gnani,
        stt_timeout_seconds=3.0,
        tts_timeout_seconds=3.0,
        total_timeout_seconds=3.0,
        clock=fake_clock,
    )
    assert assessment.fallback_used is True
    assert assessment.fallback_reason == "primary_provider_failure"
    assert assessment.stt_provider == "sarvam_saaras_v4"
    assert assessment.tts_status == "unavailable"
    assert assessment.confirmation_audio is None
    assert "গাঁদা ফুল" in assessment.confirmation_text_bn
