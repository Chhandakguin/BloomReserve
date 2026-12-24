"""Comprehensive tests for Phase 2.4 BR01 Voice Intake (audio validation, STT fallback, extraction, TTS, API)."""

from __future__ import annotations

import base64
from decimal import Decimal
import io
import json
from pathlib import Path
import struct
from typing import Any
import uuid
import wave

from fastapi.testclient import TestClient
import httpx
import pytest

from app.config import Settings, normalize_gnani_api_url
from app.db.session import create_db_engine
from app.main import create_app
from app.voice import (
    DOMAIN_KEYTERMS,
    AudioPayloadTooLargeError,
    GnaniVoiceClient,
    InvalidAudioUploadError,
    ProviderPacer,
    STTResult,
    TTSResult,
    ValidatedAudio,
    VoiceProviderUnavailableError,
    normalize_and_validate_extraction,
    validate_and_normalize_audio,
)


def _make_wav_bytes(*, duration_sec: float = 1.5, sample_rate: int = 16000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    n_frames = max(0, int(round(duration_sec * sample_rate)))
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(b"\x01\x00" * (n_frames * channels))
    return buf.getvalue()


def _make_mp4_bytes(*, duration_sec: float = 5.0, timescale: int = 1000, brand: bytes = b"3gp4") -> bytes:
    ftyp = struct.pack(">I4s4sI", 20, b"ftyp", brand, 0) + b"isom"
    dur_units = int(round(duration_sec * timescale))
    # mvhd v0 payload (96 bytes after 8-byte box header = 104 bytes total)
    mvhd_body = bytearray(96)
    struct.pack_into(">II", mvhd_body, 12, timescale, dur_units)
    mvhd = struct.pack(">I4s", 8 + len(mvhd_body), b"mvhd") + bytes(mvhd_body)
    trak = struct.pack(">I4s", 16, b"trak") + b"\x00" * 8
    moov_body = mvhd + trak
    moov = struct.pack(">I4s", 8 + len(moov_body), b"moov") + moov_body
    return ftyp + moov


def _encode_ebml_size(val: int) -> bytes:
    if val < 127:
        return bytes([0x80 | val])
    if val < 16383:
        return struct.pack(">H", 0x4000 | val)
    return struct.pack(">I", 0x10000000 | val)


def _make_webm_bytes(*, duration_ms: float | None = 4500.0, cluster_ts_ms: int | None = None) -> bytes:
    doctype = b"\x42\x82" + _encode_ebml_size(4) + b"webm"
    ebml_hdr = b"\x1a\x45\xdf\xa3" + _encode_ebml_size(len(doctype)) + doctype

    seg_parts: list[bytes] = []
    if duration_ms is not None:
        tc_scale = b"\x2a\xd7\xb1" + _encode_ebml_size(3) + (1_000_000).to_bytes(3, "big")
        dur_elem = b"\x44\x89" + _encode_ebml_size(8) + struct.pack(">d", duration_ms)
        info_body = tc_scale + dur_elem
        seg_parts.append(b"\x15\x49\xa9\x66" + _encode_ebml_size(len(info_body)) + info_body)
    else:
        seg_parts.append(b"\x16\x54\xae\x6b" + _encode_ebml_size(2) + b"\xae\x80")

    ts = 0 if cluster_ts_ms is None else cluster_ts_ms
    ts_bytes = max(1, (ts.bit_length() + 7) // 8)
    cluster_body = b"\xe7" + _encode_ebml_size(ts_bytes) + ts.to_bytes(ts_bytes, "big")
    seg_parts.append(b"\x1f\x43\xb6\x75" + _encode_ebml_size(len(cluster_body)) + cluster_body)

    seg_payload = b"".join(seg_parts)
    segment = b"\x18\x53\x80\x67" + _encode_ebml_size(len(seg_payload)) + seg_payload
    return ebml_hdr + segment


def _make_ogg_opus_bytes(*, duration_sec: float = 3.0) -> bytes:
    opus_head = b"OpusHead\x01\x01" + struct.pack("<HI", 312, 16000) + b"\x00\x00\x00"
    page1 = (
        b"OggS\x00\x02"
        + struct.pack("<qIIIB", 0, 1, 0, 0, 1)
        + bytes([len(opus_head)])
        + opus_head
    )
    granule = int(round(duration_sec * 48000)) + 312
    opus_pkt = b"\x01\x02\x03\x04"
    page2 = (
        b"OggS\x00\x04"
        + struct.pack("<qIIIB", granule, 1, 1, 0, 1)
        + bytes([len(opus_pkt)])
        + opus_pkt
    )
    return page1 + page2


def _make_flac_bytes(*, duration_sec: float = 2.0, sample_rate: int = 16000) -> bytes:
    total_samples = int(round(duration_sec * sample_rate))
    packed = (sample_rate << 44) | (0 << 41) | (15 << 36) | total_samples
    streaminfo = bytearray(34)
    struct.pack_into(">Q", streaminfo, 10, packed)
    return b"fLaC" + bytes([0x80]) + (34).to_bytes(3, "big") + bytes(streaminfo) + b"\xff\xf8\x00\x00"


def _make_mp3_bytes(*, num_frames: int = 40) -> bytes:
    # MPEG-1 Layer III, 128 kbps (br_idx=9 -> 0x90), 44100 Hz (sr_idx=0), no padding, mono
    # Frame size = 144 * 128000 // 44100 = 417 bytes; duration per frame = 1152/44100 ~= 26.122 ms
    header = bytes([0xFF, 0xFB, 0x90, 0xC0])
    frame = header + b"\x00" * (417 - 4)
    id3_tag = b"ID3\x03\x00\x00\x00\x00\x00\x0a" + b"\x00" * 10
    return id3_tag + frame * num_frames


def _make_mp3_tts_bytes() -> bytes:
    return b"ID3\x03\x00\x00\x00\x00\x00\x00" + bytes([0xFF, 0xFB, 0x90, 0x00]) + b"\x00" * 32


class FakeSTTClient:
    def __init__(
        self,
        responses: list[STTResult | Exception],
        *,
        provider_name: str = "fake_stt",
    ) -> None:
        self._responses = list(responses)
        self.provider_name = provider_name
        self.calls: list[dict[str, Any]] = []

    def transcribe(
        self,
        audio: ValidatedAudio,
        *,
        language_hint: str,
        keyterms: tuple[str, ...],
        timeout_seconds: float,
    ) -> STTResult:
        self.calls.append(
            {
                "container": audio.detected_container,
                "filename": audio.canonical_filename,
                "mime": audio.canonical_mime_type,
                "language_hint": language_hint,
                "keyterms_count": len(keyterms),
                "timeout": timeout_seconds,
            }
        )
        if not self._responses:
            raise AssertionError("Unexpected extra STT call")
        item = self._responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class FakeExtractionClient:
    def __init__(self, outputs: list[dict[str, Any] | Exception], model: str = "openai/gpt-oss-20b") -> None:
        self._outputs = list(outputs)
        self._model = model
        self.calls: list[str] = []

    def extract_draft(
        self,
        transcript: str,
        *,
        timeout_seconds: float,
    ) -> tuple[dict[str, Any], float, str]:
        self.calls.append(transcript)
        item = self._outputs.pop(0)
        if isinstance(item, Exception):
            raise item
        return item, 18.5, self._model


class FakeTTSClient:
    def __init__(self, result: TTSResult | Exception) -> None:
        self._result = result
        self.calls: list[dict[str, Any]] = []

    def synthesize_speech(
        self,
        text: str,
        *,
        language: str,
        container: str,
        timeout_seconds: float,
    ) -> TTSResult:
        self.calls.append({"text": text, "language": language, "container": container})
        if isinstance(self._result, Exception):
            raise self._result
        return self._result


def _setup_farmer_client(
    *,
    stt_primary: Any,
    stt_fallback: Any = None,
    extraction_client: Any,
    tts_client: Any = None,
    rate_limit: int = 15,
) -> tuple[TestClient, dict[str, str], Any]:
    engine = create_db_engine("sqlite:///:memory:")
    settings = Settings(
        app_env="test",
        database_url="sqlite:///:memory:",
        voice_rate_limit_per_minute=rate_limit,
    )
    app = create_app(
        engine=engine,
        settings=settings,
        stt_primary_client=stt_primary,
        stt_fallback_client=stt_fallback,
        voice_extraction_client=extraction_client,
        tts_client=tts_client,
    )
    client = TestClient(app)
    client.__enter__()
    sess = client.post("/api/sessions/demo", json={"role": "farmer"}).json()
    headers = {"Authorization": f"Bearer {sess['access_token']}"}
    return client, headers, engine


def test_gnani_url_normalization_and_secret_protection() -> None:
    assert normalize_gnani_api_url("") == "https://api.vachana.ai"
    assert normalize_gnani_api_url("https://api.gnani.ai") == "https://api.vachana.ai"
    assert normalize_gnani_api_url("https://indus.sarvam.ai/") == "https://api.vachana.ai"
    assert normalize_gnani_api_url("https://api.vachana.ai/") == "https://api.vachana.ai"
    assert normalize_gnani_api_url("https://mock.gnani.test:9000/") == "https://mock.gnani.test:9000"

    settings = Settings(
        app_env="test",
        gnani_api_url="https://indus.sarvam.ai/",
        gnani_api_key="gnani-super-secret-value",
        sarvam_api_key="sarvam-super-secret-value",
    )
    assert settings.normalized_gnani_api_url == "https://api.vachana.ai"
    text_repr = repr(settings)
    assert "gnani-super-secret-value" not in text_repr
    assert "sarvam-super-secret-value" not in text_repr


def test_audio_validation_magic_containers_durations_and_rejections() -> None:
    # 1. WAV
    wav = validate_and_normalize_audio(_make_wav_bytes(duration_sec=2.0))
    assert wav.detected_container == "wav"
    assert wav.canonical_filename == "recording.wav"
    assert wav.duration_seconds == pytest.approx(2.0, abs=0.01)

    # 2. MP4/3GP disguised with .wav filename and audio/wav MIME (real mobile quirk)
    m4a_disguised = validate_and_normalize_audio(
        _make_mp4_bytes(duration_sec=6.25),
        declared_content_type="audio/wav",
        declared_filename="farmer.wav",
    )
    assert m4a_disguised.detected_container == "mp4"
    assert m4a_disguised.canonical_filename == "recording.m4a"
    assert m4a_disguised.canonical_mime_type == "audio/mp4"
    assert m4a_disguised.sarvam_codec == "x-m4a"
    assert m4a_disguised.duration_seconds == pytest.approx(6.25, abs=0.01)
    assert m4a_disguised.container_mismatch_corrected is True

    # 3. WebM, OGG Opus, FLAC, MP3
    webm = validate_and_normalize_audio(_make_webm_bytes(duration_ms=4500.0))
    assert webm.detected_container == "webm"
    assert webm.duration_seconds == pytest.approx(4.5, abs=0.01)

    webm_stream = validate_and_normalize_audio(_make_webm_bytes(duration_ms=None, cluster_ts_ms=2200))
    assert webm_stream.detected_container == "webm"
    assert webm_stream.duration_seconds == pytest.approx(2.2, abs=0.01)

    ogg = validate_and_normalize_audio(_make_ogg_opus_bytes(duration_sec=3.0))
    assert ogg.detected_container == "ogg"
    assert ogg.duration_seconds == pytest.approx(3.0, abs=0.02)

    flac = validate_and_normalize_audio(_make_flac_bytes(duration_sec=2.5))
    assert flac.detected_container == "flac"
    assert flac.duration_seconds == pytest.approx(2.5, abs=0.01)

    mp3 = validate_and_normalize_audio(_make_mp3_bytes(num_frames=40))
    assert mp3.detected_container == "mp3"
    assert mp3.duration_seconds is not None and 1.0 < mp3.duration_seconds < 1.2

    # 4. Real farmer.wav in gitignored smoke_tests if present locally
    farmer_path = Path("private_docs/smoke_tests/farmer.wav")
    if farmer_path.exists():
        real_farmer = validate_and_normalize_audio(
            farmer_path.read_bytes(),
            declared_content_type="audio/wav",
            declared_filename="farmer.wav",
        )
        assert real_farmer.detected_container == "mp4"
        assert real_farmer.duration_seconds is not None and 15.0 < real_farmer.duration_seconds < 25.0
        assert real_farmer.container_mismatch_corrected is True

    # 5. Duration & size rejections
    with pytest.raises(AudioPayloadTooLargeError):
        validate_and_normalize_audio(_make_wav_bytes(duration_sec=1.0), max_bytes=1024)

    for oversized in (
        _make_wav_bytes(duration_sec=31.0, sample_rate=8000),
        _make_mp4_bytes(duration_sec=31.5),
        _make_webm_bytes(duration_ms=32000.0),
        _make_ogg_opus_bytes(duration_sec=30.5),
        _make_flac_bytes(duration_sec=31.0),
    ):
        with pytest.raises(InvalidAudioUploadError):
            validate_and_normalize_audio(oversized, max_duration_seconds=30.0)

    # 6. Spoofed non-audio & corrupt payloads
    for bad in (
        b"",
        b"tiny",
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 40,
        b"<html><body>not audio</body></html>",
        b"RIFF\x24\x00\x00\x00WAVEfmt ",  # truncated wav
        _make_wav_bytes(duration_sec=0.0),  # zero frames
        b"\x00\x00\x00\x14ftypisom" + b"\x00" * 32,  # missing moov
    ):
        with pytest.raises(InvalidAudioUploadError):
            validate_and_normalize_audio(bad, declared_content_type="audio/wav")

    with pytest.raises(InvalidAudioUploadError):
        validate_and_normalize_audio(_make_wav_bytes(duration_sec=1.0), declared_content_type="image/jpeg")


def test_gnani_client_pacing_container_headers_and_429_retry() -> None:
    now = [100.0]
    sleeps: list[float] = []

    def fake_clock() -> float:
        return now[0]

    def fake_sleep(sec: float) -> None:
        sleeps.append(round(sec, 3))
        now[0] += sec

    pacer = ProviderPacer(min_interval_seconds=1.1, clock=fake_clock, sleep_fn=fake_sleep)
    seen_requests: list[httpx.Request] = []
    call_count = [0]

    def handler(request: httpx.Request) -> httpx.Response:
        seen_requests.append(request)
        call_count[0] += 1
        assert request.headers["X-API-Key-ID"] == "secret-gnani-key-xyz"
        if request.url.path == "/stt/v3":
            if call_count[0] == 1:
                return httpx.Response(429, json={"error": "RATE_LIMITED"})
            body_bytes = request.read()
            assert b"recording.m4a" in body_bytes
            assert b"audio/mp4" in body_bytes
            assert b"bn-IN,hi-IN,en-IN" in body_bytes
            assert DOMAIN_KEYTERMS[0].encode("utf-8") in body_bytes
            return httpx.Response(
                200,
                json={
                    "success": True,
                    "request_id": "req-1",
                    "detected_language_code": "bn-IN",
                    "transcript": "একশো কেজি গাঁদা ফুল আছে।",
                },
            )
        assert request.url.path == "/api/v1/tts/inference"
        payload = json.loads(request.read().decode("utf-8"))
        assert payload["model"] == "timbre-v3.0"
        assert payload["voice"] == "Shivani"
        assert payload["language"] == "bn-IN"
        assert payload["audio_config"] == {"container": "mp3", "sample_rate": 24000}
        return httpx.Response(200, content=_make_mp3_tts_bytes(), headers={"content-type": "audio/mpeg"})

    client = GnaniVoiceClient(
        api_key="secret-gnani-key-xyz",
        base_url="https://api.vachana.ai",
        pacer=pacer,
        transport=httpx.MockTransport(handler),
        clock=fake_clock,
    )
    audio = validate_and_normalize_audio(
        _make_mp4_bytes(duration_sec=4.0),
        declared_content_type="audio/wav",
        declared_filename="farmer.wav",
    )

    stt_res = client.transcribe(audio, language_hint="auto", timeout_seconds=12.0)
    assert stt_res.transcript == "একশো কেজি গাঁদা ফুল আছে।"
    assert stt_res.detected_language_code == "bn-IN"

    tts_res = client.synthesize_speech("খসড়া তৈরি হয়েছে", container="mp3", timeout_seconds=10.0)
    assert tts_res.mime_type == "audio/mpeg"
    assert len(tts_res.audio_bytes) > 16
    assert len(sleeps) == 2  # paced retry + paced TTS
    assert all(s == pytest.approx(1.1, abs=0.05) for s in sleeps)

    # Verify auth failure raises VoiceProviderUnavailableError without exposing key
    auth_client = GnaniVoiceClient(
        api_key="secret-gnani-key-xyz",
        transport=httpx.MockTransport(lambda req: httpx.Response(401, json={"error": "bad key"})),
    )
    with pytest.raises(VoiceProviderUnavailableError) as exc_info:
        auth_client.transcribe(audio, timeout_seconds=5.0)
    assert "secret-gnani-key-xyz" not in str(exc_info.value)


def test_deterministic_missing_fields_and_zero_guessing() -> None:
    # Even if untrusted model returns missing_or_unresolved_fields=[] despite unit=False and total_kg=100,
    # Python clears total_kg=None and deterministically computes missing required fields.
    untrusted = {
        "flower_type": "marigold",
        "total_kg": 100,
        "quantity_unit_mentioned": False,
        "storage_condition": None,
        "district": "  পাঁশকুড়া  ",
        "min_acceptable_price_per_kg": -5,  # invalid negative price rejected safely
        "fallback_net_per_kg": None,
        "detected_language": "bn",
        "missing_or_unresolved_fields": [],
        "ambiguity_flags": [],
        "clarification_prompt_bn": None,
    }
    norm = normalize_and_validate_extraction(untrusted)
    assert norm.draft.flower_type.value == "marigold"
    assert norm.draft.total_kg is None
    assert norm.draft.min_acceptable_price_per_kg is None
    assert norm.draft.district == "পাঁশকুড়া"
    assert norm.missing_required_fields == [
        "quantity_unit",
        "total_kg",
        "storage_condition",
        "min_acceptable_price_per_kg",
    ]
    assert "missing_quantity_unit" in norm.ambiguity_flags


@pytest.mark.parametrize(
    ("transcript", "lang_hint", "stt_lang", "raw_json", "expected_flower", "expected_kg", "expected_storage", "expected_min", "expected_ready"),
    [
        (
            "আমার কাছে একশো কেজি গাঁদা ফুল রয়েছে, ছায়ায় রাখা রয়েছে, কমপক্ষে চল্লিশ টাকা কেজি, জেলা জলপাইগুড়ি।",
            "bn",
            "bn-IN",
            {
                "flower_type": "marigold",
                "total_kg": 100,
                "quantity_unit_mentioned": True,
                "storage_condition": "shaded",
                "district": "জলপাইগুড়ি",
                "min_acceptable_price_per_kg": 40,
                "fallback_net_per_kg": None,
                "detected_language": "bn",
                "missing_or_unresolved_fields": ["flower_type"],  # deliberately noisy LLM claim
                "ambiguity_flags": [],
                "clarification_prompt_bn": None,
            },
            "marigold",
            Decimal("100.000"),
            "shaded",
            Decimal("40.00"),
            True,
        ),
        (
            "मेरे पास पचास किलो गेंदा फूल हैं, कोल्ड स्टोरेज में रखा है, कम से कम चालीस रुपये प्रति किलो, जिला जलपाईगुड़ी।",
            "hi",
            "hi-IN",
            {
                "flower_type": "marigold",
                "total_kg": 50,
                "quantity_unit_mentioned": True,
                "storage_condition": "refrigerated",
                "district": "Jalpaiguri",
                "min_acceptable_price_per_kg": 40,
                "fallback_net_per_kg": None,
                "detected_language": "hi",
                "missing_or_unresolved_fields": [],
                "ambiguity_flags": [],
                "clarification_prompt_bn": None,
            },
            "marigold",
            Decimal("50.000"),
            "refrigerated",
            Decimal("40.00"),
            True,
        ),
        (
            "I harvested 120.5 kg of tuberose in Purba Medinipur kept in shaded storage, minimum 55 rupees per kg and fallback 18 rupees per kg.",
            "en",
            "en-IN",
            {
                "flower_type": "tuberose",
                "total_kg": 120.5,
                "quantity_unit_mentioned": True,
                "storage_condition": "shaded",
                "district": "Purba Medinipur",
                "min_acceptable_price_per_kg": 55,
                "fallback_net_per_kg": 18,
                "detected_language": "en",
                "missing_or_unresolved_fields": [],
                "ambiguity_flags": [],
                "clarification_prompt_bn": None,
            },
            "tuberose",
            Decimal("120.500"),
            "shaded",
            Decimal("55.00"),
            True,
        ),
        (
            "দাদা আজ morning এ 85 kg genda flower তুলেছি Panskura থেকে, normal ambient এ আছে, floor price 35 taka.",
            "mixed",
            "bn-IN",
            {
                "flower_type": "marigold",
                "total_kg": 85,
                "quantity_unit_mentioned": True,
                "storage_condition": "ambient",
                "district": "Panskura",
                "min_acceptable_price_per_kg": 35,
                "fallback_net_per_kg": None,
                "detected_language": "mixed",
                "missing_or_unresolved_fields": [],
                "ambiguity_flags": [],
                "clarification_prompt_bn": None,
            },
            "marigold",
            Decimal("85.000"),
            "ambient",
            Decimal("35.00"),
            True,
        ),
        (
            "গোলাপ ফুল আছে পঁচিশ কি তিরিশ কেজি মতো, দাম আর রাখার জায়গা এখনো ঠিক করিনি।",
            "auto",
            "bn-IN",
            {
                "flower_type": "rose",
                "total_kg": None,
                "quantity_unit_mentioned": True,
                "storage_condition": None,
                "district": None,
                "min_acceptable_price_per_kg": None,
                "fallback_net_per_kg": None,
                "detected_language": "bn",
                "missing_or_unresolved_fields": ["total_kg", "storage_condition", "min_acceptable_price_per_kg"],
                "ambiguity_flags": ["quantity_range_25_or_30_kg"],
                "clarification_prompt_bn": None,
            },
            "rose",
            None,
            None,
            None,
            False,
        ),
    ],
)
def test_voice_stt_extract_multilingual_drafts_and_no_auto_persist(
    transcript: str,
    lang_hint: str,
    stt_lang: str,
    raw_json: dict[str, Any],
    expected_flower: str,
    expected_kg: Decimal | None,
    expected_storage: str | None,
    expected_min: Decimal | None,
    expected_ready: bool,
) -> None:
    primary = FakeSTTClient(
        [
            STTResult(
                transcript=transcript,
                detected_language_code=stt_lang,
                provider_name="gnani_prisma_v3",
                provider_model="prisma-v3.0",
                latency_ms=420.0,
            )
        ]
    )
    # Fallback must NOT be invoked when primary succeeded cleanly on complete drafts!
    fallback = FakeSTTClient(
        [
            STTResult(
                transcript=transcript,
                detected_language_code=stt_lang,
                provider_name="sarvam_saaras_v4",
                provider_model="saaras:v4",
                latency_ms=910.0,
            )
        ]
    )
    extractor = FakeExtractionClient([raw_json, raw_json])
    tts = FakeTTSClient(
        TTSResult(
            audio_bytes=_make_mp3_tts_bytes(),
            mime_type="audio/mpeg",
            container="mp3",
            provider_name="gnani_timbre_v3",
            provider_model="timbre-v3.0",
            voice="Shivani",
            latency_ms=540.0,
        )
    )
    client, headers, engine = _setup_farmer_client(
        stt_primary=primary,
        stt_fallback=fallback,
        extraction_client=extractor,
        tts_client=tts,
    )
    try:
        resp = client.post(
            "/api/voice/stt-extract",
            headers=headers,
            files={"audio": ("clip.wav", _make_wav_bytes(duration_sec=2.0), "audio/wav")},
            data={"language_hint": lang_hint, "include_tts_confirmation": "true"},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["persisted"] is False
        assert body["requires_farmer_confirmation"] is True
        assert body["ready_for_confirmation"] is expected_ready
        assert body["draft"]["flower_type"] == expected_flower
        assert (Decimal(str(body["draft"]["total_kg"])) if body["draft"]["total_kg"] is not None else None) == expected_kg
        assert body["draft"]["storage_condition"] == expected_storage
        assert (
            Decimal(str(body["draft"]["min_acceptable_price_per_kg"]))
            if body["draft"]["min_acceptable_price_per_kg"] is not None
            else None
        ) == expected_min
        assert body["tts_status"] == "ok"
        assert body["confirmation_audio"]["container"] == "mp3"
        assert len(base64.b64decode(body["confirmation_audio"]["audio_base64"])) > 16

        if expected_ready:
            # Complete draft: fallback should not be called.
            assert len(fallback.calls) == 0
            assert body["fallback_used"] is False
            assert body["missing_required_fields"] == []
            assert "সংরক্ষণ করা হয়নি" in body["confirmation_text_bn"]

        # Verify ZERO harvest lots were persisted automatically before farmer confirmation.
        lots = client.get("/api/harvests", headers=headers).json()
        assert lots == []

        # Farmer explicitly confirms/edits complete draft into existing creation API.
        if expected_ready:
            save_resp = client.post(
                "/api/harvests",
                headers=headers,
                json={
                    "client_request_id": str(uuid.uuid4()),
                    "flower_type": body["draft"]["flower_type"],
                    "total_kg": str(body["draft"]["total_kg"]),
                    "storage_condition": body["draft"]["storage_condition"],
                    "district": body["draft"]["district"],
                    "min_acceptable_price_per_kg": str(body["draft"]["min_acceptable_price_per_kg"]),
                    "fallback_net_per_kg": str(body["draft"]["fallback_net_per_kg"] or "0.00"),
                },
            )
            assert save_resp.status_code == 201
            assert len(client.get("/api/harvests", headers=headers).json()) == 1
    finally:
        client.__exit__(None, None, None)
        engine.dispose()


def test_sarvam_fallback_triggers_on_primary_failure_and_noisy_unresolved_fields() -> None:
    # Case 1: Gnani times out / 429 -> Sarvam succeeds
    complete_json = {
        "flower_type": "marigold",
        "total_kg": 100,
        "quantity_unit_mentioned": True,
        "storage_condition": "shaded",
        "district": "Jalpaiguri",
        "min_acceptable_price_per_kg": 40,
        "fallback_net_per_kg": 15,
        "detected_language": "bn",
        "missing_or_unresolved_fields": [],
        "ambiguity_flags": [],
        "clarification_prompt_bn": None,
    }
    incomplete_noisy_json = {
        "flower_type": "marigold",
        "total_kg": None,
        "quantity_unit_mentioned": False,
        "storage_condition": "shaded",
        "district": "Jalpaiguri",
        "min_acceptable_price_per_kg": None,
        "fallback_net_per_kg": None,
        "detected_language": "bn",
        "missing_or_unresolved_fields": ["total_kg", "min_acceptable_price_per_kg"],
        "ambiguity_flags": ["noisy_dropped_numbers"],
        "clarification_prompt_bn": None,
    }

    primary = FakeSTTClient(
        [
            VoiceProviderUnavailableError("Gnani 429 exhausted"),
            # Second request: Gnani returns degraded noisy transcript missing qty & price
            STTResult(
                transcript="গাঁদা ফুল ছায়ায় রাখা জলপাইগুড়ি",
                detected_language_code="bn-IN",
                provider_name="gnani_prisma_v3",
                provider_model="prisma-v3.0",
                latency_ms=390.0,
            ),
        ]
    )
    fallback = FakeSTTClient(
        [
            STTResult(
                transcript="একশো কেজি গাঁদা ফুল ছায়ায় চল্লিশ টাকা জলপাইগুড়ি পনেরো টাকা বিকল্প",
                detected_language_code="bn-IN",
                provider_name="sarvam_saaras_v4",
                provider_model="saaras:v4",
                latency_ms=950.0,
            ),
            STTResult(
                transcript="একশো কেজি গাঁদা ফুল ছায়ায় চল্লিশ টাকা জলপাইগুড়ি পনেরো টাকা বিকল্প",
                detected_language_code="bn-IN",
                provider_name="sarvam_saaras_v4",
                provider_model="saaras:v4",
                latency_ms=980.0,
            ),
        ]
    )
    extractor = FakeExtractionClient([complete_json, incomplete_noisy_json, complete_json])
    # Also verify TTS failure degrades cleanly to text-only confirmation!
    tts_failing = FakeTTSClient(VoiceProviderUnavailableError("Gnani TTS rate limited"))

    client, headers, engine = _setup_farmer_client(
        stt_primary=primary,
        stt_fallback=fallback,
        extraction_client=extractor,
        tts_client=tts_failing,
    )
    try:
        r1 = client.post(
            "/api/voice/stt-extract",
            headers=headers,
            files={"audio": ("noisy.webm", _make_webm_bytes(duration_ms=5000.0), "video/webm")},
        )
        assert r1.status_code == 200
        b1 = r1.json()
        assert b1["stt_provider"] == "sarvam_saaras_v4"
        assert b1["fallback_used"] is True
        assert b1["fallback_reason"] == "primary_provider_failure"
        assert b1["fallback_adopted"] is True
        assert b1["tts_status"] == "unavailable"
        assert b1["confirmation_audio"] is None
        assert "গাঁদা ফুল" in b1["confirmation_text_bn"]

        r2 = client.post(
            "/api/voice/stt-extract",
            headers=headers,
            files={"audio": ("noisy2.ogg", _make_ogg_opus_bytes(duration_sec=5.0), "audio/ogg")},
        )
        assert r2.status_code == 200
        b2 = r2.json()
        assert b2["fallback_used"] is True
        assert b2["fallback_reason"] == "unresolved_critical_fields"
        assert b2["fallback_adopted"] is True
        assert b2["stt_provider"] == "sarvam_saaras_v4"
        assert b2["ready_for_confirmation"] is True
        assert Decimal(str(b2["draft"]["total_kg"])) == Decimal("100.000")
    finally:
        client.__exit__(None, None, None)
        engine.dispose()


def test_sarvam_and_groq_clients_error_mapping() -> None:
    from types import SimpleNamespace
    from app.voice import GroqExtractionClient, SarvamSTTClient, VoiceMalformedResponseError

    seen_sarvam: list[dict[str, Any]] = []

    class FakeSarvamSDK:
        class _STT:
            def transcribe(self, **kwargs: Any) -> Any:
                seen_sarvam.append(kwargs)
                return SimpleNamespace(
                    transcript="দাদা একশো কেজি গাঁদা ফুল আছে",
                    language_code="bn-IN",
                    request_id="sarvam-req-1",
                )

        speech_to_text = _STT()

    sarvam = SarvamSTTClient(api_key="sarvam-test-key", sdk_factory=lambda k: FakeSarvamSDK())
    audio = validate_and_normalize_audio(
        _make_mp4_bytes(duration_sec=3.0),
        declared_content_type="audio/wav",
        declared_filename="farmer.wav",
    )
    res = sarvam.transcribe(audio, language_hint="auto", timeout_seconds=10.0)
    assert res.provider_name == "sarvam_saaras_v4"
    assert res.transcript == "দাদা একশো কেজি গাঁদা ফুল আছে"
    assert seen_sarvam[0]["input_audio_codec"] == "x-m4a"
    assert seen_sarvam[0]["language_code"] == "unknown"
    assert seen_sarvam[0]["mode"] == "codemix"

    class FakeGroqSDK:
        class _Completions:
            def create(self, **kwargs: Any) -> Any:
                assert kwargs["model"] == "openai/gpt-oss-20b"
                assert kwargs["reasoning_effort"] == "low"
                assert kwargs["temperature"] == 0
                assert kwargs["max_completion_tokens"] == 2048
                assert kwargs["response_format"]["json_schema"]["strict"] is True
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content="{not-json"))]
                )

        def __init__(self) -> None:
            self.chat = SimpleNamespace(completions=self._Completions())

    groq_client = GroqExtractionClient(api_key="groq-test-key", sdk_client=FakeGroqSDK())
    with pytest.raises(VoiceMalformedResponseError):
        groq_client.extract_draft("test transcript", timeout_seconds=10.0)


def test_voice_auth_role_rate_limit_upload_bounds_and_double_failure() -> None:
    primary = FakeSTTClient([VoiceProviderUnavailableError("Gnani down")])
    fallback = FakeSTTClient([VoiceProviderUnavailableError("Sarvam down")])
    extractor = FakeExtractionClient([])
    client, headers, engine = _setup_farmer_client(
        stt_primary=primary,
        stt_fallback=fallback,
        extraction_client=extractor,
        rate_limit=1,
    )
    try:
        # Clear TestClient cookie jar from demo session bootstrap before unauth check.
        client.cookies.clear()
        r_unauth = client.post(
            "/api/voice/stt-extract",
            files={"audio": ("clip.wav", _make_wav_bytes(), "audio/wav")},
        )
        assert r_unauth.status_code == 401

        # Buyer role -> 403 (using Authorization header and cleared cookies)
        buyer_sess = client.post("/api/sessions/demo", json={"role": "buyer"}).json()
        client.cookies.clear()
        r_buyer = client.post(
            "/api/voice/stt-extract",
            headers={"Authorization": f"Bearer {buyer_sess['access_token']}"},
            files={"audio": ("clip.wav", _make_wav_bytes(), "audio/wav")},
        )
        assert r_buyer.status_code == 403

        # Spoofed non-audio image -> 422 before consuming rate limit
        r_bad = client.post(
            "/api/voice/stt-extract",
            headers=headers,
            files={"audio": ("fake.wav", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32, "audio/wav")},
        )
        assert r_bad.status_code == 422

        # Duration > 30s -> 422 before consuming rate limit
        r_long = client.post(
            "/api/voice/stt-extract",
            headers=headers,
            files={"audio": ("long.wav", _make_wav_bytes(duration_sec=31.0, sample_rate=8000), "audio/wav")},
        )
        assert r_long.status_code == 422

        # Oversized upload (> 10 MB) -> 413 before consuming rate limit
        r_big = client.post(
            "/api/voice/stt-extract",
            headers=headers,
            files={"audio": ("huge.wav", b"RIFF" + b"\x00" * (10 * 1024 * 1024 + 16), "audio/wav")},
        )
        assert r_big.status_code == 413

        # First valid farmer call hits double STT failure -> 503
        r_503 = client.post(
            "/api/voice/stt-extract",
            headers=headers,
            files={"audio": ("clip.wav", _make_wav_bytes(), "audio/wav")},
        )
        assert r_503.status_code == 503

        # Second farmer call within 1-per-min rate limit -> 429 with Retry-After
        r_429 = client.post(
            "/api/voice/stt-extract",
            headers=headers,
            files={"audio": ("clip.wav", _make_wav_bytes(), "audio/wav")},
        )
        assert r_429.status_code == 429
        assert int(r_429.headers["retry-after"]) >= 1
    finally:
        client.__exit__(None, None, None)
        engine.dispose()


def test_truncated_and_header_only_wav_rejected_before_stt_calls() -> None:
    """P2-03 regression: reject header-only and partially truncated WAVs with 422 before STT."""
    valid_wav = _make_wav_bytes(duration_sec=1.0, sample_rate=16000)
    assert len(valid_wav) == 44 + 32000

    # 1. Header-only 44-byte WAV (declares 16000 frames / 32000 bytes, 0 actual PCM bytes)
    header_only_wav = valid_wav[:44]
    with pytest.raises(InvalidAudioUploadError, match="Truncated WAV"):
        validate_and_normalize_audio(header_only_wav, declared_content_type="audio/wav")

    # 2. Partially truncated WAV (half of declared PCM bytes missing)
    partial_wav = valid_wav[: 44 + 16000]
    with pytest.raises(InvalidAudioUploadError, match="Truncated WAV"):
        validate_and_normalize_audio(partial_wav, declared_content_type="audio/wav")

    # 3. Single-byte mid-frame truncation (missing final 1 byte of last frame)
    off_by_one_wav = valid_wav[:-1]
    with pytest.raises(InvalidAudioUploadError, match="Truncated WAV"):
        validate_and_normalize_audio(off_by_one_wav, declared_content_type="audio/wav")

    # 4. Valid WAV with trailing metadata chunk after complete PCM data + 30.0s boundary preserved
    trailing_chunk = b"JUNK" + struct.pack("<I", 4) + b"\x00\x00\x00\x00"
    valid_with_trailing = bytearray(valid_wav + trailing_chunk)
    struct.pack_into("<I", valid_with_trailing, 4, len(valid_with_trailing) - 8)
    validated_trailing = validate_and_normalize_audio(bytes(valid_with_trailing))
    assert validated_trailing.detected_container == "wav"
    assert validated_trailing.duration_seconds == pytest.approx(1.0, abs=0.01)

    boundary_30s = validate_and_normalize_audio(
        _make_wav_bytes(duration_sec=30.0, sample_rate=8000), max_duration_seconds=30.0
    )
    assert boundary_30s.duration_seconds == pytest.approx(30.0, abs=0.01)
    with pytest.raises(InvalidAudioUploadError):
        validate_and_normalize_audio(
            _make_wav_bytes(duration_sec=30.5, sample_rate=8000), max_duration_seconds=30.0
        )

    # 5. End-to-end POST /api/voice/stt-extract rejects truncated WAVs with 422 & zero STT calls
    primary = FakeSTTClient([])
    fallback = FakeSTTClient([])
    extractor = FakeExtractionClient([])
    client, headers, engine = _setup_farmer_client(
        stt_primary=primary,
        stt_fallback=fallback,
        extraction_client=extractor,
    )
    try:
        for bad_name, bad_bytes in (
            ("header_only.wav", header_only_wav),
            ("partial.wav", partial_wav),
            ("off_by_one.wav", off_by_one_wav),
        ):
            resp = client.post(
                "/api/voice/stt-extract",
                headers=headers,
                files={"audio": (bad_name, bad_bytes, "audio/wav")},
            )
            assert resp.status_code == 422
        assert len(primary.calls) == 0
        assert len(fallback.calls) == 0
        assert len(extractor.calls) == 0
    finally:
        client.__exit__(None, None, None)
        engine.dispose()


def test_p2_04_extreme_exponents_oversized_and_boundary_harvest_decimals() -> None:
    """P2-04 regression: enforce HarvestLot NUMERIC(10,3)/(12,2) bounds before quantization."""
    base = {
        "flower_type": "marigold",
        "total_kg": 100,
        "quantity_unit_mentioned": True,
        "storage_condition": "shaded",
        "district": "Jalpaiguri",
        "min_acceptable_price_per_kg": 40,
        "fallback_net_per_kg": 15,
        "detected_language": "bn",
        "missing_or_unresolved_fields": [],
        "ambiguity_flags": [],
        "clarification_prompt_bn": None,
    }

    # 1. Extreme exponents & oversized quantities (including rounding past 9999999.999)
    for bad_kg, expected_flag in (
        (1e30, "out_of_range_total_kg"),
        (1e308, "out_of_range_total_kg"),
        ("1e1000", "out_of_range_total_kg"),
        (10_000_000, "out_of_range_total_kg"),
        ("9999999.9999", "out_of_range_total_kg"),
        (1e-300, "underflow_total_kg"),
        ("1e-1000", "underflow_total_kg"),
        (float("inf"), "non_finite_total_kg"),
        (float("nan"), "non_finite_total_kg"),
    ):
        norm = normalize_and_validate_extraction({**base, "total_kg": bad_kg})
        assert norm.draft.total_kg is None
        assert "total_kg" in norm.missing_required_fields
        assert expected_flag in norm.ambiguity_flags

    # 2. Extreme exponents & oversized prices (including rounding past 9999999999.99)
    for bad_price, expected_flag in (
        (1e30, "out_of_range_min_acceptable_price_per_kg"),
        ("1e1000", "out_of_range_min_acceptable_price_per_kg"),
        (10_000_000_000, "out_of_range_min_acceptable_price_per_kg"),
        ("9999999999.999", "out_of_range_min_acceptable_price_per_kg"),
        (1e-300, "underflow_min_acceptable_price_per_kg"),
    ):
        norm = normalize_and_validate_extraction(
            {**base, "min_acceptable_price_per_kg": bad_price}
        )
        assert norm.draft.min_acceptable_price_per_kg is None
        assert "min_acceptable_price_per_kg" in norm.missing_required_fields
        assert expected_flag in norm.ambiguity_flags

    # Positive sub-paisa fallback must not fabricate 0.00; explicit 0.00 is allowed
    norm_tiny_fb = normalize_and_validate_extraction({**base, "fallback_net_per_kg": 1e-300})
    assert norm_tiny_fb.draft.fallback_net_per_kg is None
    assert "underflow_fallback_net_per_kg" in norm_tiny_fb.ambiguity_flags

    norm_zero_fb = normalize_and_validate_extraction({**base, "fallback_net_per_kg": 0})
    assert norm_zero_fb.draft.fallback_net_per_kg == Decimal("0.00")
    assert norm_zero_fb.ambiguity_flags == []

    # 3. Valid exact HarvestLot schema boundaries (lower and upper) accepted & persistable
    for kg_val, min_p_val, fb_val in (
        ("0.001", "0.01", "0.00"),
        ("9999999.999", "9999999999.99", "9999999999.99"),
    ):
        norm_ok = normalize_and_validate_extraction(
            {
                **base,
                "total_kg": kg_val,
                "min_acceptable_price_per_kg": min_p_val,
                "fallback_net_per_kg": fb_val,
            }
        )
        assert norm_ok.draft.total_kg == Decimal(kg_val)
        assert norm_ok.draft.min_acceptable_price_per_kg == Decimal(min_p_val)
        assert norm_ok.draft.fallback_net_per_kg == Decimal(fb_val)
        assert norm_ok.missing_required_fields == []
        assert norm_ok.ambiguity_flags == []

    # 4. End-to-end /api/voice/stt-extract with extreme LLM numbers returns 200 (never 500)
    #    and upper-boundary valid draft saves cleanly via POST /api/harvests (201).
    primary = FakeSTTClient(
        [
            STTResult(
                transcript="একশো কেজি গাঁদা ফুল আছে ছায়ায়",
                detected_language_code="bn-IN",
                provider_name="gnani_prisma_v3",
                provider_model="prisma-v3.0",
                latency_ms=20.0,
            ),
            STTResult(
                transcript="গাঁদা ফুল আছে ছায়ায়",
                detected_language_code="bn-IN",
                provider_name="gnani_prisma_v3",
                provider_model="prisma-v3.0",
                latency_ms=20.0,
            ),
        ]
    )
    extractor = FakeExtractionClient(
        [
            {
                **base,
                "total_kg": 1e30,
                "min_acceptable_price_per_kg": 1e50,
                "fallback_net_per_kg": 1e-300,
            },
            {
                **base,
                "total_kg": "9999999.999",
                "min_acceptable_price_per_kg": "9999999999.99",
                "fallback_net_per_kg": "9999999999.99",
            },
        ]
    )
    client, headers, engine = _setup_farmer_client(
        stt_primary=primary,
        stt_fallback=None,
        extraction_client=extractor,
        tts_client=None,
    )
    try:
        r_ext = client.post(
            "/api/voice/stt-extract",
            headers=headers,
            files={"audio": ("clip.wav", _make_wav_bytes(), "audio/wav")},
            data={"include_tts_confirmation": "false"},
        )
        assert r_ext.status_code == 200
        b_ext = r_ext.json()
        assert b_ext["ready_for_confirmation"] is False
        assert b_ext["draft"]["total_kg"] is None
        assert b_ext["draft"]["min_acceptable_price_per_kg"] is None
        assert b_ext["draft"]["fallback_net_per_kg"] is None
        assert "total_kg" in b_ext["missing_required_fields"]
        assert "min_acceptable_price_per_kg" in b_ext["missing_required_fields"]

        r_max = client.post(
            "/api/voice/stt-extract",
            headers=headers,
            files={"audio": ("clip.wav", _make_wav_bytes(), "audio/wav")},
            data={"include_tts_confirmation": "false"},
        )
        assert r_max.status_code == 200
        draft = r_max.json()["draft"]
        r_save = client.post(
            "/api/harvests",
            headers=headers,
            json={
                "client_request_id": str(uuid.uuid4()),
                "flower_type": draft["flower_type"],
                "total_kg": str(draft["total_kg"]),
                "storage_condition": draft["storage_condition"],
                "district": draft["district"],
                "min_acceptable_price_per_kg": str(draft["min_acceptable_price_per_kg"]),
                "fallback_net_per_kg": str(draft["fallback_net_per_kg"]),
            },
        )
        assert r_save.status_code == 201
        assert Decimal(r_save.json()["total_kg"]) == Decimal("9999999.999")
        assert Decimal(r_save.json()["min_acceptable_price_per_kg"]) == Decimal("9999999999.99")
    finally:
        client.__exit__(None, None, None)
        engine.dispose()
