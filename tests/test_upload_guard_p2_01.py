"""Regression tests for P2-01: unauthenticated/oversized multipart upload resource exhaustion.

Verifies the scoped ASGI `MultipartUploadGuardMiddleware` on:
- `POST /api/voice/stt-extract`
- `POST /api/harvests/{lot_id}/inspect`

Proves:
1. Unauthenticated (`401`), invalid/expired token (`401`), and buyer-role (`403`) requests
   are rejected BEFORE reading any request body bytes (`receive` reads 0 bytes) and BEFORE
   multipart parsing or provider execution.
2. Fixed-length (`Content-Length`) oversized uploads return `413` with 0 body bytes read.
3. Chunked (no `Content-Length`) oversized uploads abort immediately upon crossing the
   cumulative limit (`413`) without draining the remaining stream.
4. Unexpected extra files (2+ files or wrong file field name) return `422` with 0 provider calls.
5. Valid authenticated farmer uploads (Bearer and HttpOnly cookie, fixed-length and chunked)
   succeed cleanly (`200`) with all existing validation preserved.
"""

from __future__ import annotations

import io
import json
import tempfile
from typing import Any
import uuid
import wave

from fastapi.testclient import TestClient
from PIL import Image
import pytest
import starlette.formparsers as starlette_formparsers
from starlette.formparsers import MultiPartParser

from app.config import Settings
from app.db.session import create_db_engine
from app.main import create_app
from app.risk import WeatherFetchResult, WeatherObservation
from app.voice import STTResult, TTSResult
from datetime import datetime, timezone


def _make_wav_bytes(duration_sec: float = 1.0, sample_rate: int = 8000) -> bytes:
    buf = io.BytesIO()
    n_frames = int(round(duration_sec * sample_rate))
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x01\x00" * n_frames)
    return buf.getvalue()


def _make_jpeg_bytes(size: tuple[int, int] = (128, 128)) -> bytes:
    img = Image.new("RGB", size, color=(255, 190, 20))
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _build_multipart_body(boundary: str, parts: list[tuple[str, str | None, str | None, bytes]]) -> bytes:
    chunks: list[bytes] = []
    b_bytes = boundary.encode("ascii")
    for name, filename, content_type, data in parts:
        chunks.append(b"--" + b_bytes + b"\r\n")
        if filename is not None:
            chunks.append(
                f'Content-Disposition: form-data; name="{name}"; filename="{filename}"\r\n'.encode("utf-8")
            )
            if content_type:
                chunks.append(f"Content-Type: {content_type}\r\n".encode("utf-8"))
        else:
            chunks.append(f'Content-Disposition: form-data; name="{name}"\r\n'.encode("utf-8"))
        chunks.append(b"\r\n")
        chunks.append(data)
        chunks.append(b"\r\n")
    chunks.append(b"--" + b_bytes + b"--\r\n")
    return b"".join(chunks)


class CountingSTTClient:
    def __init__(self) -> None:
        self.calls = 0

    def transcribe(self, *args: Any, **kwargs: Any) -> STTResult:
        self.calls += 1
        return STTResult(
            transcript="একশো কেজি গাঁদা ফুল ছায়ায় আছে, চল্লিশ টাকা কেজি, জেলা জলপাইগুড়ি।",
            detected_language_code="bn-IN",
            provider_name="gnani_prisma_v3",
            provider_model="prisma-v3.0",
            latency_ms=10.0,
        )


class CountingExtractionClient:
    def __init__(self) -> None:
        self.calls = 0

    def extract_draft(self, *args: Any, **kwargs: Any) -> tuple[dict[str, Any], float, str]:
        self.calls += 1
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


class CountingVisionClient:
    def __init__(self) -> None:
        self.calls = 0

    def inspect_image_json(self, *args: Any, **kwargs: Any) -> tuple[str, float]:
        self.calls += 1
        payload = {
            "is_flower_harvest": True,
            "image_clarity": "sufficient",
            "detected_flower_type": "marigold",
            "observed_condition": "fresh",
            "visible_cues": ["bright_petals"],
        }
        return json.dumps(payload), 15.0


class CountingWeatherClient:
    def __init__(self) -> None:
        self.calls = 0

    def fetch_current(self, *, lat: float, lng: float, **kwargs: Any) -> WeatherFetchResult:
        self.calls += 1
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


async def _invoke_asgi_upload(
    app: Any,
    *,
    path: str,
    headers: list[tuple[bytes, bytes]],
    chunks: list[bytes],
    root_path: str = "",
) -> tuple[int, dict[str, Any], int, int]:
    """Invoke ASGI app directly and return `(status, json_body, receive_calls, bytes_read)`."""
    full_path = f"{root_path}{path}"
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "root_path": root_path,
        "path": full_path,
        "raw_path": full_path.encode("ascii"),
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }
    receive_calls = 0
    bytes_read = 0
    idx = 0

    async def receive() -> dict[str, Any]:
        nonlocal receive_calls, bytes_read, idx
        receive_calls += 1
        if idx < len(chunks):
            data = chunks[idx]
            idx += 1
            bytes_read += len(data)
            return {
                "type": "http.request",
                "body": data,
                "more_body": idx < len(chunks),
            }
        return {"type": "http.request", "body": b"", "more_body": False}

    resp_status = 0
    resp_body_parts: list[bytes] = []

    async def send(message: dict[str, Any]) -> None:
        nonlocal resp_status
        if message["type"] == "http.response.start":
            resp_status = message["status"]
        elif message["type"] == "http.response.body":
            resp_body_parts.append(message.get("body", b""))

    await app(scope, receive, send)
    raw = b"".join(resp_body_parts)
    parsed = json.loads(raw.decode("utf-8")) if raw else {}
    return resp_status, parsed, receive_calls, bytes_read


def _build_test_app(
    *,
    max_image_bytes: int = 32 * 1024,
    max_audio_bytes: int = 32 * 1024,
) -> tuple[Any, Any, CountingSTTClient, CountingExtractionClient, CountingVisionClient, CountingWeatherClient]:
    engine = create_db_engine("sqlite:///:memory:")
    settings = Settings(
        app_env="test",
        database_url="sqlite:///:memory:",
        vision_max_image_bytes=max_image_bytes,
        voice_max_audio_bytes=max_audio_bytes,
    )
    stt = CountingSTTClient()
    ext = CountingExtractionClient()
    vis = CountingVisionClient()
    wx = CountingWeatherClient()
    app = create_app(
        engine=engine,
        settings=settings,
        vision_client=vis,
        weather_client=wx,
        stt_primary_client=stt,
        stt_fallback_client=None,
        voice_extraction_client=ext,
        tts_client=None,
    )
    return app, engine, stt, ext, vis, wx


@pytest.mark.asyncio
@pytest.mark.parametrize("root_path", ["", "/bloom"])
async def test_unauthenticated_and_buyer_oversized_uploads_read_zero_body_bytes(
    monkeypatch: pytest.MonkeyPatch,
    root_path: str,
) -> None:
    app, engine, stt, ext, vis, wx = _build_test_app()
    parse_calls = 0
    spool_calls = 0
    orig_parse = MultiPartParser.parse
    orig_spool = tempfile.SpooledTemporaryFile

    async def spy_parse(self: Any) -> Any:
        nonlocal parse_calls
        parse_calls += 1
        return await orig_parse(self)

    def spy_spool(*args: Any, **kwargs: Any) -> Any:
        nonlocal spool_calls
        spool_calls += 1
        return orig_spool(*args, **kwargs)

    monkeypatch.setattr(MultiPartParser, "parse", spy_parse)
    monkeypatch.setattr(tempfile, "SpooledTemporaryFile", spy_spool)
    if hasattr(starlette_formparsers, "SpooledTemporaryFile"):
        monkeypatch.setattr(starlette_formparsers, "SpooledTemporaryFile", spy_spool)

    with TestClient(app) as client:
        farmer = client.post("/api/sessions/demo", json={"role": "farmer"}).json()
        fh = {"Authorization": f"Bearer {farmer['access_token']}"}
        client.cookies.clear()
        buyer = client.post(
            "/api/sessions/demo/switch-role", headers=fh, json={"role": "buyer"}
        ).json()
        buyer_token = buyer["access_token"]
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
        lot_id = lot["id"]

        huge_chunk = b"A" * (512 * 1024)  # 512 KiB per chunk (far above 32 KiB limit)
        base_headers = [
            (b"content-type", b"multipart/form-data; boundary=testbound"),
            (b"content-length", str(len(huge_chunk) * 10).encode("ascii")),
        ]

        # 1. Unauthenticated oversized uploads to BOTH endpoints -> 401 with 0 bytes read & 0 spools!
        for path in ("/api/voice/stt-extract", f"/api/harvests/{lot_id}/inspect"):
            st, body, rcalls, bread = await _invoke_asgi_upload(
                app,
                path=path,
                headers=base_headers,
                chunks=[huge_chunk] * 10,
                root_path=root_path,
            )
            assert st == 401
            assert rcalls == 0
            assert bread == 0

            # Also test chunked (no Content-Length) unauthenticated upload -> 401 with 0 bytes read!
            st_c, _, rcalls_c, bread_c = await _invoke_asgi_upload(
                app,
                path=path,
                headers=[(b"content-type", b"multipart/form-data; boundary=testbound")],
                chunks=[huge_chunk] * 10,
                root_path=root_path,
            )
            assert st_c == 401
            assert rcalls_c == 0
            assert bread_c == 0

        # 2. Authenticated BUYER oversized uploads to BOTH endpoints -> 403 with 0 bytes read & 0 spools!
        buyer_headers = base_headers + [
            (b"authorization", f"Bearer {buyer_token}".encode("ascii"))
        ]
        for path in ("/api/voice/stt-extract", f"/api/harvests/{lot_id}/inspect"):
            st_b, _, rcalls_b, bread_b = await _invoke_asgi_upload(
                app,
                path=path,
                headers=buyer_headers,
                chunks=[huge_chunk] * 10,
                root_path=root_path,
            )
            assert st_b == 403
            assert rcalls_b == 0
            assert bread_b == 0

    assert parse_calls == 0
    assert spool_calls == 0
    assert stt.calls == 0
    assert ext.calls == 0
    assert vis.calls == 0
    assert wx.calls == 0
    engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("root_path", ["", "/bloom"])
async def test_authenticated_oversized_fixed_and_chunked_uploads_enforce_cumulative_cap(
    root_path: str,
) -> None:
    app, engine, stt, ext, vis, wx = _build_test_app(
        max_image_bytes=32 * 1024,
        max_audio_bytes=32 * 1024,
    )
    with TestClient(app) as client:
        farmer = client.post("/api/sessions/demo", json={"role": "farmer"}).json()
        farmer_token = farmer["access_token"]
        fh = {"Authorization": f"Bearer {farmer_token}"}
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
        lot_id = lot["id"]

        auth_hdr = (b"authorization", f"Bearer {farmer_token}".encode("ascii"))
        ct_hdr = (b"content-type", b"multipart/form-data; boundary=testbound")
        # 20 chunks of 32 KiB = 640 KiB total; max_body_bytes = 32 KiB + 64 KiB = 96 KiB.
        chunks_20 = [b"X" * (32 * 1024)] * 20

        for path in ("/api/voice/stt-extract", f"/api/harvests/{lot_id}/inspect"):
            # Fixed-length oversized Content-Length -> 413 with ZERO bytes read from stream!
            st_cl, _, rcalls_cl, bread_cl = await _invoke_asgi_upload(
                app,
                path=path,
                headers=[
                    auth_hdr,
                    ct_hdr,
                    (b"content-length", str(640 * 1024).encode("ascii")),
                ],
                chunks=chunks_20,
                root_path=root_path,
            )
            assert st_cl == 413
            assert rcalls_cl == 0
            assert bread_cl == 0

            # Chunked oversized upload (no Content-Length) -> 413 stopping immediately after 4th chunk (128 KiB),
            # never draining remaining 16 chunks!
            st_ch, _, rcalls_ch, bread_ch = await _invoke_asgi_upload(
                app,
                path=path,
                headers=[auth_hdr, ct_hdr],
                chunks=chunks_20,
                root_path=root_path,
            )
            assert st_ch == 413
            assert rcalls_ch == 4
            assert bread_ch == 128 * 1024

    assert stt.calls == 0
    assert ext.calls == 0
    assert vis.calls == 0
    assert wx.calls == 0
    engine.dispose()


def test_extra_files_rejected_and_valid_authenticated_uploads_succeed() -> None:
    app, engine, stt, ext, vis, wx = _build_test_app(
        max_image_bytes=256 * 1024,
        max_audio_bytes=256 * 1024,
    )
    with TestClient(app) as client:
        farmer = client.post("/api/sessions/demo", json={"role": "farmer"}).json()
        farmer_token = farmer["access_token"]
        fh = {"Authorization": f"Bearer {farmer_token}"}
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
        lot_id = lot["id"]

        wav_bytes = _make_wav_bytes()
        jpg_bytes = _make_jpeg_bytes()

        # 1. Extra second file alongside expected audio -> 422, 0 provider calls
        r_extra_voice = client.post(
            "/api/voice/stt-extract",
            headers=fh,
            files=[
                ("audio", ("clip.wav", wav_bytes, "audio/wav")),
                ("extra_file", ("junk.bin", b"junk" * 100, "application/octet-stream")),
            ],
        )
        assert r_extra_voice.status_code == 422

        # 2. Single file under unexpected field name -> 422, 0 provider calls
        r_wrong_field = client.post(
            "/api/voice/stt-extract",
            headers=fh,
            files=[("rogue_upload", ("clip.wav", wav_bytes, "audio/wav"))],
        )
        assert r_wrong_field.status_code == 422

        # 3. Extra second file alongside expected image -> 422, 0 provider calls
        r_extra_img = client.post(
            f"/api/harvests/{lot_id}/inspect",
            headers=fh,
            files=[
                ("image", ("flower.jpg", jpg_bytes, "image/jpeg")),
                ("image", ("flower2.jpg", jpg_bytes, "image/jpeg")),
            ],
        )
        assert r_extra_img.status_code == 422

        assert stt.calls == 0
        assert ext.calls == 0
        assert vis.calls == 0
        assert wx.calls == 0

        # 4. Valid authenticated farmer voice upload (via Bearer) -> 200 OK
        r_ok_voice = client.post(
            "/api/voice/stt-extract",
            headers=fh,
            files={"audio": ("clip.wav", wav_bytes, "audio/wav")},
            data={"language_hint": "bn", "include_tts_confirmation": "false"},
        )
        assert r_ok_voice.status_code == 200
        assert r_ok_voice.json()["persisted"] is False
        assert stt.calls == 1
        assert ext.calls == 1

        # 5. Valid authenticated farmer image upload (via HttpOnly cookie without Authorization header!) -> 200 OK
        r_ok_img = client.post(
            f"/api/harvests/{lot_id}/inspect",
            files={"image": ("flower.jpg", jpg_bytes, "image/jpeg")},
        )
        assert r_ok_img.status_code == 200
        assert r_ok_img.json()["observed_condition"] == "fresh"
        assert vis.calls == 1
        assert wx.calls == 1

    engine.dispose()


@pytest.mark.asyncio
async def test_valid_authenticated_chunked_upload_succeeds() -> None:
    app, engine, stt, ext, _vis, _wx = _build_test_app(max_audio_bytes=256 * 1024)
    with TestClient(app) as client:
        farmer = client.post("/api/sessions/demo", json={"role": "farmer"}).json()
        farmer_token = farmer["access_token"]
        wav_bytes = _make_wav_bytes()
        boundary = "chunkedbound123"
        raw_mp = _build_multipart_body(
            boundary,
            [
                ("audio", "clip.wav", "audio/wav", wav_bytes),
                ("language_hint", None, None, b"bn"),
                ("include_tts_confirmation", None, None, b"false"),
            ],
        )
        # Stream in 4 KiB chunks with NO Content-Length header.
        chunks = [raw_mp[i : i + 4096] for i in range(0, len(raw_mp), 4096)]
        st, body, rcalls, bread = await _invoke_asgi_upload(
            app,
            path="/api/voice/stt-extract",
            headers=[
                (b"authorization", f"Bearer {farmer_token}".encode("ascii")),
                (b"content-type", f"multipart/form-data; boundary={boundary}".encode("ascii")),
            ],
            chunks=chunks,
        )
        assert st == 200
        assert body["persisted"] is False
        assert rcalls == len(chunks)
        assert bread == len(raw_mp)
        assert stt.calls == 1
        assert ext.calls == 1
    engine.dispose()


@pytest.mark.asyncio
async def test_tiny_chunk_buffering_and_nonempty_root_path_extra_and_valid_uploads() -> None:
    """Verify bounded bytearray coalescing on tiny chunks + nonempty root_path on both endpoints."""
    # max_file_bytes = 32 KiB -> max_body_bytes = 96 KiB
    app, engine, stt, ext, vis, wx = _build_test_app(
        max_image_bytes=32 * 1024,
        max_audio_bytes=32 * 1024,
    )
    with TestClient(app) as client:
        farmer = client.post("/api/sessions/demo", json={"role": "farmer"}).json()
        farmer_token = farmer["access_token"]
        fh = {"Authorization": f"Bearer {farmer_token}"}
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
        lot_id = lot["id"]

        auth_hdr = (b"authorization", f"Bearer {farmer_token}".encode("ascii"))

        # 1. Tiny 16-byte chunks streaming a valid WAV upload under root_path="/bloom" -> 200 OK
        wav_bytes = _make_wav_bytes(duration_sec=0.5, sample_rate=8000)  # ~8 KiB
        boundary = "tinybound1"
        raw_voice_mp = _build_multipart_body(
            boundary,
            [
                ("audio", "clip.wav", "audio/wav", wav_bytes),
                ("include_tts_confirmation", None, None, b"false"),
            ],
        )
        tiny_voice_chunks = [raw_voice_mp[i : i + 16] for i in range(0, len(raw_voice_mp), 16)]
        assert len(tiny_voice_chunks) > 400
        st_v, body_v, rcalls_v, bread_v = await _invoke_asgi_upload(
            app,
            path="/api/voice/stt-extract",
            root_path="/bloom",
            headers=[
                auth_hdr,
                (b"content-type", f"multipart/form-data; boundary={boundary}".encode("ascii")),
            ],
            chunks=tiny_voice_chunks,
        )
        assert st_v == 200
        assert body_v["persisted"] is False
        assert rcalls_v == len(tiny_voice_chunks)
        assert bread_v == len(raw_voice_mp)
        assert stt.calls == 1 and ext.calls == 1

        # 2. Tiny 16-byte chunks streaming a valid JPEG upload under root_path="/bloom" -> 200 OK
        jpg_bytes = _make_jpeg_bytes()
        raw_img_mp = _build_multipart_body(
            boundary,
            [("image", "flower.jpg", "image/jpeg", jpg_bytes)],
        )
        tiny_img_chunks = [raw_img_mp[i : i + 16] for i in range(0, len(raw_img_mp), 16)]
        st_i, body_i, _, _ = await _invoke_asgi_upload(
            app,
            path=f"/api/harvests/{lot_id}/inspect",
            root_path="/bloom",
            headers=[
                auth_hdr,
                (b"content-type", f"multipart/form-data; boundary={boundary}".encode("ascii")),
            ],
            chunks=tiny_img_chunks,
        )
        assert st_i == 200
        assert body_i["observed_condition"] == "fresh"
        assert vis.calls == 1 and wx.calls == 1

        # 3. Extra file under nonempty root_path="/bloom" -> 422 with zero extra provider calls
        raw_extra_mp = _build_multipart_body(
            boundary,
            [
                ("image", "flower.jpg", "image/jpeg", jpg_bytes),
                ("extra", "junk.bin", "application/octet-stream", b"junk" * 50),
            ],
        )
        st_ex, _, _, _ = await _invoke_asgi_upload(
            app,
            path=f"/api/harvests/{lot_id}/inspect",
            root_path="/bloom",
            headers=[
                auth_hdr,
                (b"content-type", f"multipart/form-data; boundary={boundary}".encode("ascii")),
            ],
            chunks=[raw_extra_mp],
        )
        assert st_ex == 422
        assert vis.calls == 1 and wx.calls == 1

        # 4. Tiny 64-byte chunks exceeding max_body_bytes (96 KiB = 1536 chunks) -> 413 immediately on chunk 1537
        tiny_oversized = [b"Z" * 64] * 2000  # 128 KiB total
        st_ov, _, rcalls_ov, bread_ov = await _invoke_asgi_upload(
            app,
            path="/api/voice/stt-extract",
            root_path="/bloom",
            headers=[
                auth_hdr,
                (b"content-type", f"multipart/form-data; boundary={boundary}".encode("ascii")),
            ],
            chunks=tiny_oversized,
        )
        assert st_ov == 413
        assert rcalls_ov == 1537
        assert bread_ov == 1537 * 64
        assert stt.calls == 1 and ext.calls == 1

    engine.dispose()
