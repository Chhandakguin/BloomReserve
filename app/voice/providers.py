"""Provider clients and rate pacing for BR01 voice STT, Groq extraction, and Gnani TTS."""

from __future__ import annotations

from dataclasses import dataclass
import json
import math
import threading
import time
from typing import Any, Callable, Protocol

from groq import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    Groq,
    PermissionDeniedError,
    RateLimitError,
)
import httpx
from sarvamai import SarvamAI
from sarvamai.core.api_error import ApiError as SarvamApiError

from app.config import Settings
from app.voice.audio_validation import ValidatedAudio
from app.voice.errors import (
    VoiceMalformedResponseError,
    VoiceProviderUnavailableError,
)

_PLACEHOLDER_KEYS = frozenset(
    {
        "",
        "replace-with-gnani-api-key",
        "replace-with-sarvam-api-key",
        "replace-with-groq-api-key",
        "changeme",
        "secret",
    }
)

DOMAIN_KEYTERMS: tuple[str, ...] = (
    "গাঁদা",
    "গোলাপ",
    "রজনীগন্ধা",
    "জুঁই",
    "গেন্দা",
    "गुलाब",
    "गेंदा",
    "रजनीगंधा",
    "चमेली",
    "marigold",
    "rose",
    "tuberose",
    "jasmine",
    "kg",
    "kilogram",
    "কেজি",
    "কিলোগ্রাম",
    "किलो",
    "किलोग्राम",
    "টাকা",
    "रुपये",
    "rupees",
    "হিমঘর",
    "ঠান্ডা ঘর",
    "ছায়া",
    "খোলা জায়গা",
    "कोल्ड स्टोरेज",
    "छाया",
    "refrigerated",
    "shaded",
    "ambient",
    "Panskura",
    "Kolaghat",
    "Jalpaiguri",
    "Purba Medinipur",
    "Kalimpong",
    "Nadia",
    "Howrah",
    "Ranaghat",
    "পাঁশকুড়া",
    "জলপাইগুড়ি",
    "নদিয়া",
    "কালিম্পং",
    "জলপাইगुड़ी",
)

_GNANI_TOPIC = (
    "Flower farmer harvest registration in India with flower type, weight in kg, "
    "storage condition, district, minimum price and fallback price in rupees"
)

_GNANI_LANGUAGE_HINTS: dict[str, str] = {
    "auto": "bn-IN,hi-IN,en-IN",
    "mixed": "bn-IN,hi-IN,en-IN",
    "bn": "bn-IN,en-IN",
    "hi": "hi-IN,en-IN",
    "en": "en-IN",
}

_SARVAM_LANGUAGE_HINTS: dict[str, str] = {
    "auto": "unknown",
    "mixed": "unknown",
    "bn": "bn-IN",
    "hi": "hi-IN",
    "en": "en-IN",
}

HARVEST_DRAFT_JSON_SCHEMA: dict[str, Any] = {
    "name": "harvest_voice_draft",
    "strict": True,
    "schema": {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "flower_type": {
                "type": ["string", "null"],
                "enum": ["marigold", "rose", "tuberose", "jasmine", "other", None],
            },
            "total_kg": {"type": ["number", "null"]},
            "quantity_unit_mentioned": {"type": "boolean"},
            "storage_condition": {
                "type": ["string", "null"],
                "enum": ["ambient", "shaded", "refrigerated", None],
            },
            "district": {"type": ["string", "null"]},
            "min_acceptable_price_per_kg": {"type": ["number", "null"]},
            "fallback_net_per_kg": {"type": ["number", "null"]},
            "detected_language": {
                "type": "string",
                "enum": ["bn", "hi", "en", "mixed"],
            },
            "missing_or_unresolved_fields": {
                "type": "array",
                "items": {
                    "type": "string",
                    "enum": [
                        "flower_type",
                        "total_kg",
                        "quantity_unit",
                        "storage_condition",
                        "district",
                        "min_acceptable_price_per_kg",
                        "fallback_net_per_kg",
                    ],
                },
            },
            "ambiguity_flags": {
                "type": "array",
                "items": {"type": "string"},
            },
            "clarification_prompt_bn": {"type": ["string", "null"]},
        },
        "required": [
            "flower_type",
            "total_kg",
            "quantity_unit_mentioned",
            "storage_condition",
            "district",
            "min_acceptable_price_per_kg",
            "fallback_net_per_kg",
            "detected_language",
            "missing_or_unresolved_fields",
            "ambiguity_flags",
            "clarification_prompt_bn",
        ],
    },
}

EXTRACTION_SYSTEM_PROMPT = """You extract structured flower harvest drafts for Indian farmers from speech transcripts.
STRICT RULES:
1. NEVER guess or invent missing quantities, weight units, prices, storage conditions, or districts.
2. Flower mappings: গাঁদা / गेंदा / genda / marigold -> "marigold"; গোলাপ / गुलाब / golap / rose -> "rose"; রজনীগন্ধা / रजनीगंधा / tuberose -> "tuberose"; জুঁই / चमेली / jasmine -> "jasmine". Only use "other" if a flower type is explicitly named that is not one of the four.
3. Quantity rule: ONLY populate `total_kg` when an explicit weight unit in kilograms (কেজি, কিলোগ্রাম, किलो, किलोग्राम, kg, kilo) is stated AND the number is unambiguous. If the speaker omits the unit (e.g. "100 marigold flowers") or gives an uncertain range (e.g. "25 or 30 kg"), set `total_kg` to null, set `quantity_unit_mentioned` accurately, and describe the issue in `ambiguity_flags`.
4. Storage mappings: খোলা জায়গা / সাধারণ তাপমাত্রা / খোলা / normal / open / ambient -> "ambient"; ছায়া / छाया / shaded / shed -> "shaded"; হিমঘর / ঠান্ডা ঘর / কোল্ড স্টোরেজ / कोल्ड स्टोरेज / ठंडे कमरे / cold storage / refrigerated -> "refrigerated". If not mentioned or uncertain, set `storage_condition` to null.
5. Price rule: ONLY populate `min_acceptable_price_per_kg` or `fallback_net_per_kg` if explicitly stated and unambiguous. Never invent defaults or guess an uncertain price range.
"""


@dataclass(frozen=True)
class STTResult:
    """Normalized Speech-to-Text output from Gnani or Sarvam."""

    transcript: str
    detected_language_code: str | None
    provider_name: str
    provider_model: str
    latency_ms: float
    request_id: str | None = None


@dataclass(frozen=True)
class TTSResult:
    """Normalized Text-to-Speech confirmation audio from Gnani Timbre v3."""

    audio_bytes: bytes
    mime_type: str
    container: str
    provider_name: str
    provider_model: str
    voice: str
    latency_ms: float


class VoiceSTTClient(Protocol):
    """Protocol for primary/fallback speech-to-text providers."""

    def transcribe(
        self,
        audio: ValidatedAudio,
        *,
        language_hint: str,
        keyterms: tuple[str, ...],
        timeout_seconds: float,
    ) -> STTResult: ...


class VoiceExtractionClient(Protocol):
    """Protocol for strict structured extraction from a speech transcript."""

    def extract_draft(
        self,
        transcript: str,
        *,
        timeout_seconds: float,
    ) -> tuple[dict[str, Any], float, str]: ...


class VoiceTTSClient(Protocol):
    """Protocol for Bengali/Hindi speech confirmation synthesis."""

    def synthesize_speech(
        self,
        text: str,
        *,
        language: str,
        container: str,
        timeout_seconds: float,
    ) -> TTSResult: ...


class ProviderPacer:
    """Thread-safe minimum-interval request pacer (e.g. Gnani 1 RPS quota)."""

    def __init__(
        self,
        min_interval_seconds: float = 1.05,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        self.min_interval_seconds = max(0.0, float(min_interval_seconds))
        self._clock = clock
        self._sleep = sleep_fn
        self._lock = threading.Lock()
        self._next_allowed_at: float = 0.0

    def wait_turn(self, *, timeout_seconds: float | None = None) -> None:
        """Reserve a paced slot and sleep outside the lock if remaining budget allows."""
        with self._lock:
            now = self._clock()
            scheduled = max(now, self._next_allowed_at)
            wait_s = scheduled - now
            if timeout_seconds is not None and (
                timeout_seconds <= 0.1 or wait_s >= (timeout_seconds - 0.1)
            ):
                raise VoiceProviderUnavailableError(
                    "Remaining voice request budget exhausted while pacing Gnani API calls."
                )
            self._next_allowed_at = scheduled + self.min_interval_seconds
        if wait_s > 0.0:
            self._sleep(wait_s)


def _is_valid_tts_audio(container: str, payload: bytes) -> bool:
    if len(payload) < 16:
        return False
    if container == "wav":
        return payload[:4] == b"RIFF" and payload[8:12] == b"WAVE"
    if container == "mp3":
        return payload[:3] == b"ID3" or (
            payload[0] == 0xFF and (payload[1] & 0xE0) == 0xE0
        )
    return False


class GnaniVoiceClient:
    """HTTP client for Gnani Vachana REST STT (`prisma-v3.0`) and TTS (`timbre-v3.0`)."""

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://api.vachana.ai",
        stt_model: str = "prisma-v3.0",
        tts_model: str = "timbre-v3.0",
        tts_voice: str = "Shivani",
        pacer: ProviderPacer | None = None,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._api_key = api_key.strip()
        self._base_url = base_url.strip().rstrip("/")
        self._stt_model = stt_model
        self._tts_model = tts_model
        self._tts_voice = tts_voice
        self._pacer = pacer or ProviderPacer()
        self._transport = transport
        self._clock = clock

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        pacer: ProviderPacer | None = None,
    ) -> GnaniVoiceClient:
        return cls(
            api_key=settings.gnani_api_key.get_secret_value(),
            base_url=settings.normalized_gnani_api_url,
            stt_model=settings.gnani_stt_model,
            tts_model=settings.gnani_tts_model,
            tts_voice=settings.gnani_tts_voice,
            pacer=pacer or ProviderPacer(settings.gnani_min_interval_seconds),
        )

    def _require_key(self) -> str:
        if self._api_key in _PLACEHOLDER_KEYS:
            raise VoiceProviderUnavailableError(
                "GNANI_API_KEY is not configured; cannot contact Gnani Vachana API."
            )
        return self._api_key

    def transcribe(
        self,
        audio: ValidatedAudio,
        *,
        language_hint: str = "auto",
        keyterms: tuple[str, ...] = DOMAIN_KEYTERMS,
        timeout_seconds: float = 12.0,
    ) -> STTResult:
        api_key = self._require_key()
        lang_code = _GNANI_LANGUAGE_HINTS.get(language_hint, "bn-IN,hi-IN,en-IN")
        keyterms_csv = ",".join(keyterms[:200])
        deadline = self._clock() + max(0.0, float(timeout_seconds))

        for attempt in range(2):
            remaining = deadline - self._clock()
            if remaining <= 0.1:
                raise VoiceProviderUnavailableError(
                    "Gnani STT request budget exhausted before call."
                )
            self._pacer.wait_turn(timeout_seconds=remaining)
            call_timeout = deadline - self._clock()
            if call_timeout <= 0.1:
                raise VoiceProviderUnavailableError(
                    "Gnani STT request budget exhausted during pacing."
                )
            t0 = self._clock()
            try:
                with httpx.Client(
                    timeout=call_timeout, transport=self._transport
                ) as client:
                    resp = client.post(
                        f"{self._base_url}/stt/v3",
                        headers={"X-API-Key-ID": api_key},
                        data={
                            "model": self._stt_model,
                            "language_code": lang_code,
                            "keyterms": keyterms_csv,
                            "topic": _GNANI_TOPIC,
                        },
                        files={
                            "audio_file": (
                                audio.canonical_filename,
                                audio.raw_bytes,
                                audio.canonical_mime_type,
                            )
                        },
                    )
            except httpx.TimeoutException as exc:
                raise VoiceProviderUnavailableError(
                    "Gnani STT request timed out."
                ) from exc
            except httpx.HTTPError as exc:
                raise VoiceProviderUnavailableError(
                    f"Gnani STT network error: {type(exc).__name__}"
                ) from exc

            latency_ms = round((self._clock() - t0) * 1000.0, 2)
            if resp.status_code == 429:
                # Retry once only if enough budget remains for another 1 RPS wait + HTTP round-trip.
                if (
                    attempt == 0
                    and (deadline - self._clock())
                    > (self._pacer.min_interval_seconds + 2.0)
                ):
                    continue
                raise VoiceProviderUnavailableError(
                    "Gnani STT rate limited (HTTP 429)."
                )
            if resp.status_code in (401, 403):
                raise VoiceProviderUnavailableError(
                    "Gnani STT authentication rejected."
                )
            if resp.status_code >= 500 or resp.status_code != 200:
                raise VoiceProviderUnavailableError(
                    f"Gnani STT failed with HTTP {resp.status_code}."
                )

            try:
                data = resp.json()
            except Exception as exc:
                raise VoiceMalformedResponseError(
                    "Gnani STT returned invalid JSON."
                ) from exc
            if not isinstance(data, dict) or data.get("success") is False:
                raise VoiceMalformedResponseError(
                    "Gnani STT returned unsuccessful payload."
                )

            raw_transcript = data.get("transcript")
            if raw_transcript is None or not isinstance(raw_transcript, str):
                raise VoiceMalformedResponseError(
                    "Gnani STT response missing transcript string."
                )
            detected_lang = data.get("detected_language_code")
            req_id = data.get("request_id")
            return STTResult(
                transcript=raw_transcript.strip(),
                detected_language_code=(
                    str(detected_lang) if detected_lang is not None else None
                ),
                provider_name="gnani_prisma_v3",
                provider_model=self._stt_model,
                latency_ms=latency_ms,
                request_id=str(req_id) if req_id is not None else None,
            )

        raise VoiceProviderUnavailableError("Gnani STT retries exhausted.")

    def synthesize_speech(
        self,
        text: str,
        *,
        language: str = "bn-IN",
        container: str = "mp3",
        timeout_seconds: float = 10.0,
    ) -> TTSResult:
        api_key = self._require_key()
        clean_container = "wav" if container == "wav" else "mp3"
        audio_config: dict[str, Any] = {
            "container": clean_container,
            "sample_rate": 24000,
        }
        if clean_container == "wav":
            audio_config["encoding"] = "linear_pcm"

        deadline = self._clock() + max(0.0, float(timeout_seconds))
        remaining = deadline - self._clock()
        if remaining <= 0.1:
            raise VoiceProviderUnavailableError(
                "Gnani TTS request budget exhausted before call."
            )
        self._pacer.wait_turn(timeout_seconds=remaining)
        call_timeout = deadline - self._clock()
        if call_timeout <= 0.1:
            raise VoiceProviderUnavailableError(
                "Gnani TTS request budget exhausted during pacing."
            )
        t0 = self._clock()
        try:
            with httpx.Client(
                timeout=call_timeout, transport=self._transport
            ) as client:
                resp = client.post(
                    f"{self._base_url}/api/v1/tts/inference",
                    headers={"X-API-Key-ID": api_key},
                    json={
                        "text": text,
                        "voice": self._tts_voice,
                        "model": self._tts_model,
                        "language": language,
                        "speed": 1.0,
                        "audio_config": audio_config,
                    },
                )
        except httpx.TimeoutException as exc:
            raise VoiceProviderUnavailableError(
                "Gnani TTS request timed out."
            ) from exc
        except httpx.HTTPError as exc:
            raise VoiceProviderUnavailableError(
                f"Gnani TTS network error: {type(exc).__name__}"
            ) from exc

        latency_ms = round((self._clock() - t0) * 1000.0, 2)
        if resp.status_code != 200:
            raise VoiceProviderUnavailableError(
                f"Gnani TTS failed with HTTP {resp.status_code}."
            )
        if not _is_valid_tts_audio(clean_container, resp.content):
            raise VoiceMalformedResponseError(
                "Gnani TTS returned empty or invalid audio bytes."
            )

        mime = "audio/wav" if clean_container == "wav" else "audio/mpeg"
        return TTSResult(
            audio_bytes=resp.content,
            mime_type=mime,
            container=clean_container,
            provider_name="gnani_timbre_v3",
            provider_model=self._tts_model,
            voice=self._tts_voice,
            latency_ms=latency_ms,
        )


class SarvamSTTClient:
    """Optional Sarvam `saaras:v4` codemix STT fallback client."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "saaras:v4",
        mode: str = "codemix",
        sdk_factory: Callable[[str], Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._api_key = api_key.strip()
        self._model = model
        self._mode = mode
        self._sdk_factory = sdk_factory or (lambda key: SarvamAI(api_subscription_key=key))
        self._clock = clock

    @classmethod
    def from_settings(cls, settings: Settings) -> SarvamSTTClient:
        return cls(
            api_key=settings.sarvam_api_key.get_secret_value(),
            model=settings.sarvam_stt_model,
        )

    @property
    def is_configured(self) -> bool:
        return self._api_key not in _PLACEHOLDER_KEYS

    def transcribe(
        self,
        audio: ValidatedAudio,
        *,
        language_hint: str = "auto",
        keyterms: tuple[str, ...] = DOMAIN_KEYTERMS,
        timeout_seconds: float = 12.0,
    ) -> STTResult:
        if not self.is_configured:
            raise VoiceProviderUnavailableError(
                "SARVAM_API_KEY is not configured for fallback STT."
            )
        lang_code = _SARVAM_LANGUAGE_HINTS.get(language_hint, "unknown")
        timeout_int = max(1, int(math.ceil(timeout_seconds)))
        t0 = self._clock()
        try:
            client = self._sdk_factory(self._api_key)
            resp = client.speech_to_text.transcribe(
                file=(
                    audio.canonical_filename,
                    audio.raw_bytes,
                    audio.canonical_mime_type,
                ),
                model=self._model,
                mode=self._mode,
                language_code=lang_code,
                input_audio_codec=audio.sarvam_codec,
                request_options={
                    "timeout_in_seconds": timeout_int,
                    "max_retries": 0,
                },
            )
        except SarvamApiError as exc:
            raise VoiceProviderUnavailableError(
                f"Sarvam STT failed with HTTP {getattr(exc, 'status_code', 'error')}."
            ) from exc
        except httpx.TimeoutException as exc:
            raise VoiceProviderUnavailableError(
                "Sarvam STT request timed out."
            ) from exc
        except Exception as exc:
            raise VoiceProviderUnavailableError(
                f"Sarvam STT error: {type(exc).__name__}"
            ) from exc

        latency_ms = round((self._clock() - t0) * 1000.0, 2)
        transcript = getattr(resp, "transcript", None)
        if not isinstance(transcript, str):
            raise VoiceMalformedResponseError(
                "Sarvam STT response missing transcript string."
            )
        detected = getattr(resp, "language_code", None)
        req_id = getattr(resp, "request_id", None)
        return STTResult(
            transcript=transcript.strip(),
            detected_language_code=str(detected) if detected is not None else None,
            provider_name="sarvam_saaras_v4",
            provider_model=self._model,
            latency_ms=latency_ms,
            request_id=str(req_id) if req_id is not None else None,
        )


class GroqExtractionClient:
    """Groq strict JSON-Schema extraction client using `openai/gpt-oss-20b`."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "openai/gpt-oss-20b",
        sdk_client: Any | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._api_key = api_key.strip()
        self._model = model
        self._sdk_client = sdk_client
        self._clock = clock

    @classmethod
    def from_settings(cls, settings: Settings) -> GroqExtractionClient:
        return cls(
            api_key=settings.groq_api_key.get_secret_value(),
            model=settings.groq_extraction_model,
        )

    def extract_draft(
        self,
        transcript: str,
        *,
        timeout_seconds: float = 12.0,
    ) -> tuple[dict[str, Any], float, str]:
        if self._sdk_client is None and self._api_key in _PLACEHOLDER_KEYS:
            raise VoiceProviderUnavailableError(
                "GROQ_API_KEY is not configured; cannot extract structured harvest draft."
            )

        client = self._sdk_client or Groq(
            api_key=self._api_key,
            timeout=max(1.0, float(timeout_seconds)),
            max_retries=0,
        )
        t0 = self._clock()
        try:
            response = client.chat.completions.create(
                model=self._model,
                messages=[
                    {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
                    {"role": "user", "content": f"Transcript:\n{transcript}"},
                ],
                response_format={
                    "type": "json_schema",
                    "json_schema": HARVEST_DRAFT_JSON_SCHEMA,
                },
                reasoning_effort="low",
                temperature=0,
                max_completion_tokens=2048,
                timeout=max(1.0, float(timeout_seconds)),
            )
        except (AuthenticationError, PermissionDeniedError) as exc:
            raise VoiceProviderUnavailableError(
                "Groq extraction authentication rejected."
            ) from exc
        except RateLimitError as exc:
            raise VoiceProviderUnavailableError(
                "Groq extraction rate limit reached; retry shortly."
            ) from exc
        except (APITimeoutError, APIConnectionError) as exc:
            raise VoiceProviderUnavailableError(
                "Groq extraction request timed out or could not connect."
            ) from exc
        except (APIStatusError, BadRequestError) as exc:
            raise VoiceProviderUnavailableError(
                "Groq extraction provider error."
            ) from exc
        except Exception as exc:
            raise VoiceProviderUnavailableError(
                f"Unexpected Groq extraction failure: {type(exc).__name__}"
            ) from exc

        latency_ms = round((self._clock() - t0) * 1000.0, 2)
        try:
            content = response.choices[0].message.content
        except (AttributeError, IndexError, TypeError) as exc:
            raise VoiceMalformedResponseError(
                "Groq extraction response missing completion choice content."
            ) from exc
        if not isinstance(content, str) or not content.strip():
            raise VoiceMalformedResponseError(
                "Groq extraction returned empty response content."
            )
        try:
            parsed = json.loads(content)
        except json.JSONDecodeError as exc:
            raise VoiceMalformedResponseError(
                "Groq extraction returned invalid JSON."
            ) from exc
        if not isinstance(parsed, dict):
            raise VoiceMalformedResponseError(
                "Groq extraction payload must be a JSON object."
            )
        return parsed, latency_ms, self._model
