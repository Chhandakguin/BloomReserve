"""Deterministic harvest draft validation, Sarvam fallback orchestration, and Bengali confirmations."""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
import re
import time
from typing import Any, Callable

from app.db.models import FlowerType, StorageCondition
from app.voice.audio_validation import ValidatedAudio
from app.voice.errors import (
    InvalidAudioUploadError,
    VoiceMalformedResponseError,
    VoiceOperationError,
    VoiceProviderUnavailableError,
)
from app.voice.providers import (
    DOMAIN_KEYTERMS,
    STTResult,
    TTSResult,
    VoiceExtractionClient,
    VoiceSTTClient,
    VoiceTTSClient,
)

_KG_QUANTUM = Decimal("0.001")
_INR_QUANTUM = Decimal("0.01")
# Exact inclusive upper bounds matching `HarvestLot` QuantizedDecimal(10, 3) and QuantizedDecimal(12, 2).
_MAX_HARVEST_KG = Decimal("9999999.999")
_MAX_HARVEST_PRICE_INR = Decimal("9999999999.99")

_REQUIRED_EXTRACTION_KEYS = frozenset(
    {
        "flower_type",
        "total_kg",
        "quantity_unit_mentioned",
        "storage_condition",
        "district",
        "min_acceptable_price_per_kg",
        "fallback_net_per_kg",
        "detected_language",
        "ambiguity_flags",
    }
)

_FLOWER_BN: dict[FlowerType, str] = {
    FlowerType.MARIGOLD: "গাঁদা ফুল",
    FlowerType.ROSE: "গোলাপ ফুল",
    FlowerType.TUBEROSE: "রজনীগন্ধা ফুল",
    FlowerType.JASMINE: "জুঁই ফুল",
    FlowerType.OTHER: "অন্যান্য ফুল",
}

_STORAGE_BN: dict[StorageCondition, str] = {
    StorageCondition.AMBIENT: "খোলা অবস্থায়",
    StorageCondition.SHADED: "ছায়ায়",
    StorageCondition.REFRIGERATED: "হিমঘরে",
}

_FIELD_LABELS_BN: dict[str, str] = {
    "flower_type": "ফুলের ধরন",
    "quantity_unit": "ওজনের একক (কেজি)",
    "total_kg": "মোট পরিমাণ (কেজি)",
    "storage_condition": "সংরক্ষণের অবস্থা (খোলা/ছায়া/হিমঘর)",
    "min_acceptable_price_per_kg": "প্রতি কেজি ন্যূনতম দাম (টাকা)",
}

_FLOWER_EN: dict[FlowerType, str] = {
    FlowerType.MARIGOLD: "marigold",
    FlowerType.ROSE: "rose",
    FlowerType.TUBEROSE: "tuberose",
    FlowerType.JASMINE: "jasmine",
    FlowerType.OTHER: "other flowers",
}

_STORAGE_EN: dict[StorageCondition, str] = {
    StorageCondition.AMBIENT: "ambient storage",
    StorageCondition.SHADED: "shaded storage",
    StorageCondition.REFRIGERATED: "refrigerated storage",
}

_QUANTITY_AMBIGUITY_TOKENS = (
    "range",
    "quantity",
    "weight",
    "unit",
    "or ",
    "kg",
    "kilo",
    "কেজি",
    "কি ",
    "বা ",
    "या ",
    "পরিমাণ",
    "একক",
)


@dataclass(frozen=True)
class HarvestVoiceDraft:
    """Editable harvest creation draft aligned with `POST /api/harvests` (`HarvestCreateRequest`)."""

    flower_type: FlowerType | None = None
    total_kg: Decimal | None = None
    storage_condition: StorageCondition | None = None
    district: str | None = None
    min_acceptable_price_per_kg: Decimal | None = None
    fallback_net_per_kg: Decimal | None = None


@dataclass(frozen=True)
class ConfirmationAudioPayload:
    """Spoken Bengali TTS audio attachment returned alongside text confirmation."""

    mime_type: str
    container: str
    audio_base64: str
    byte_length: int
    provider_name: str
    provider_model: str
    voice: str
    latency_ms: float


@dataclass(frozen=True)
class VoiceExtractionAssessment:
    """Full Phase 2.4 voice intake result — draft-only, never persisted automatically."""

    transcript: str
    detected_language: str
    stt_provider: str
    stt_model: str
    stt_detected_language_code: str | None
    fallback_used: bool
    fallback_reason: str | None
    fallback_adopted: bool | None
    extraction_model: str
    audio_container: str
    audio_duration_seconds: float | None
    audio_byte_length: int
    container_mismatch_corrected: bool
    draft: HarvestVoiceDraft
    quantity_unit_mentioned: bool
    missing_required_fields: list[str] = field(default_factory=list)
    optional_recommended_fields: list[str] = field(default_factory=list)
    ambiguity_flags: list[str] = field(default_factory=list)
    ready_for_confirmation: bool = False
    confirmation_text_bn: str = ""
    confirmation_text_en: str = ""
    tts_status: str = "skipped"
    confirmation_audio: ConfirmationAudioPayload | None = None
    stt_latency_ms: float = 0.0
    fallback_stt_latency_ms: float | None = None
    extraction_latency_ms: float = 0.0
    total_latency_ms: float = 0.0
    requires_farmer_confirmation: bool = True
    persisted: bool = False


def is_usable_transcript(transcript: str) -> bool:
    """Return True if an STT transcript contains meaningful speech characters."""
    cleaned = transcript.strip()
    if len(cleaned) < 4:
        return False
    word_chars = [ch for ch in cleaned if ch.isalnum()]
    if len(word_chars) < 4:
        return False
    tokens = [tok for tok in re.split(r"\s+", cleaned) if any(c.isalnum() for c in tok)]
    return len(tokens) >= 2 or len(word_chars) >= 8


def _parse_optional_decimal(
    value: Any,
    *,
    quantum: Decimal,
    max_value: Decimal,
    allow_zero: bool,
    field_name: str,
    ambiguity_flags: list[str],
) -> Decimal | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        ambiguity_flags.append(f"invalid_{field_name}_type")
        return None
    try:
        dec = Decimal(str(value))
    except InvalidOperation:
        ambiguity_flags.append(f"invalid_{field_name}_format")
        return None
    if not dec.is_finite():
        ambiguity_flags.append(f"non_finite_{field_name}")
        return None
    if allow_zero:
        if dec < Decimal("0"):
            ambiguity_flags.append(f"negative_{field_name}")
            return None
    else:
        if dec <= Decimal("0"):
            ambiguity_flags.append(f"non_positive_{field_name}")
            return None
    # Enforce schema upper bound BEFORE quantization so extreme exponents (e.g. 1e30)
    # never reach `Decimal.quantize()` and raise uncaught `InvalidOperation`.
    if dec > max_value:
        ambiguity_flags.append(f"out_of_range_{field_name}")
        return None
    try:
        quantized = dec.quantize(quantum, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        ambiguity_flags.append(f"invalid_{field_name}_precision")
        return None
    if quantized > max_value:
        ambiguity_flags.append(f"out_of_range_{field_name}")
        return None
    if dec > Decimal("0") and quantized <= Decimal("0"):
        ambiguity_flags.append(f"underflow_{field_name}")
        return None
    return quantized


def _format_decimal_clean(value: Decimal) -> str:
    text = format(value, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text


def render_confirmation_bn(
    draft: HarvestVoiceDraft,
    *,
    missing_required_fields: list[str],
    ambiguity_flags: list[str],
) -> str:
    """Build deterministic Bengali draft summary or targeted clarification prompt."""
    recognized_parts: list[str] = []
    if draft.total_kg is not None:
        recognized_parts.append(f"{_format_decimal_clean(draft.total_kg)} কেজি")
    if draft.flower_type is not None:
        recognized_parts.append(_FLOWER_BN[draft.flower_type])
    if draft.storage_condition is not None:
        recognized_parts.append(_STORAGE_BN[draft.storage_condition])
    if draft.district:
        recognized_parts.append(f"জেলা {draft.district}")
    if draft.min_acceptable_price_per_kg is not None:
        recognized_parts.append(
            f"ন্যূনতম দাম প্রতি কেজি {_format_decimal_clean(draft.min_acceptable_price_per_kg)} টাকা"
        )
    if draft.fallback_net_per_kg is not None:
        recognized_parts.append(
            f"বিকল্প দাম প্রতি কেজি {_format_decimal_clean(draft.fallback_net_per_kg)} টাকা"
        )

    if missing_required_fields or ambiguity_flags:
        missing_labels = [
            _FIELD_LABELS_BN.get(field_key, field_key)
            for field_key in missing_required_fields
        ]
        summary_prefix = (
            f"এখনো পর্যন্ত বোঝা গেছে: {', '.join(recognized_parts)}। "
            if recognized_parts
            else ""
        )
        if missing_labels:
            return (
                f"{summary_prefix}খসড়া সম্পূর্ণ করতে অনুগ্রহ করে নিশ্চিত করুন: "
                f"{', '.join(missing_labels)}। এখনই কিছু সংরক্ষণ করা হয়নি।"
            )
        return (
            f"{summary_prefix}তথ্যে কিছু অস্পষ্টতা রয়েছে; অনুগ্রহ করে পরিমাণ ও দাম মিলিয়ে নিশ্চিত করুন। "
            "এখনই কিছু সংরক্ষণ করা হয়নি।"
        )

    return (
        f"আপনার ফসলের খসড়া তৈরি হয়েছে: {', '.join(recognized_parts)}। "
        "এখনই সংরক্ষণ করা হয়নি; তথ্য মিলিয়ে নিশ্চিত করলে সংরক্ষণ করা হবে।"
    )


def render_confirmation_en(
    draft: HarvestVoiceDraft,
    *,
    missing_required_fields: list[str],
    ambiguity_flags: list[str],
) -> str:
    """Build deterministic English draft confirmation matching the Bengali confirmation."""
    parts: list[str] = []
    if draft.total_kg is not None:
        parts.append(f"{_format_decimal_clean(draft.total_kg)} kg")
    if draft.flower_type is not None:
        parts.append(_FLOWER_EN[draft.flower_type])
    if draft.storage_condition is not None:
        parts.append(f"in {_STORAGE_EN[draft.storage_condition]}")
    if draft.district:
        parts.append(f"from {draft.district}")
    if draft.min_acceptable_price_per_kg is not None:
        parts.append(
            f"minimum price INR {_format_decimal_clean(draft.min_acceptable_price_per_kg)}/kg"
        )
    if draft.fallback_net_per_kg is not None:
        parts.append(
            f"fallback INR {_format_decimal_clean(draft.fallback_net_per_kg)}/kg"
        )

    if missing_required_fields or ambiguity_flags:
        prefix = f"Captured so far: {', '.join(parts)}. " if parts else ""
        if missing_required_fields:
            return (
                f"{prefix}Please clarify missing or ambiguous required fields: "
                f"{', '.join(missing_required_fields)}. Nothing has been saved yet."
            )
        return (
            f"{prefix}Please review ambiguous details ({', '.join(ambiguity_flags)}). "
            "Nothing has been saved yet."
        )

    return (
        f"Harvest draft prepared: {', '.join(parts)}. "
        "Nothing is saved yet; please review and confirm before saving."
    )


@dataclass(frozen=True)
class _NormalizedExtraction:
    draft: HarvestVoiceDraft
    detected_language: str
    quantity_unit_mentioned: bool
    missing_required_fields: list[str]
    optional_recommended_fields: list[str]
    ambiguity_flags: list[str]


def normalize_and_validate_extraction(
    raw_payload: dict[str, Any],
    *,
    stt_detected_language_code: str | None = None,
) -> _NormalizedExtraction:
    """Strictly validate untrusted LLM JSON output and compute missing fields deterministically."""
    if not isinstance(raw_payload, dict) or not _REQUIRED_EXTRACTION_KEYS.issubset(
        raw_payload.keys()
    ):
        raise VoiceMalformedResponseError(
            "Extraction payload is missing required schema fields."
        )

    qty_unit_mentioned = raw_payload.get("quantity_unit_mentioned")
    if not isinstance(qty_unit_mentioned, bool):
        raise VoiceMalformedResponseError(
            "Extraction payload `quantity_unit_mentioned` must be a boolean."
        )

    raw_flags = raw_payload.get("ambiguity_flags")
    if not isinstance(raw_flags, list):
        raise VoiceMalformedResponseError(
            "Extraction payload `ambiguity_flags` must be a list."
        )
    ambiguity_flags: list[str] = []
    for item in raw_flags:
        if isinstance(item, str):
            stripped = item.strip()[:160]
            if stripped and stripped not in ambiguity_flags:
                ambiguity_flags.append(stripped)

    # Flower type enum validation
    raw_flower = raw_payload.get("flower_type")
    flower_type: FlowerType | None = None
    if raw_flower is not None:
        if isinstance(raw_flower, str):
            try:
                flower_type = FlowerType(raw_flower.strip().lower())
            except ValueError:
                ambiguity_flags.append("unrecognized_flower_type")
        else:
            ambiguity_flags.append("invalid_flower_type")

    # Storage condition enum validation
    raw_storage = raw_payload.get("storage_condition")
    storage_condition: StorageCondition | None = None
    if raw_storage is not None:
        if isinstance(raw_storage, str):
            try:
                storage_condition = StorageCondition(raw_storage.strip().lower())
            except ValueError:
                ambiguity_flags.append("unrecognized_storage_condition")
        else:
            ambiguity_flags.append("invalid_storage_condition")

    # Quantity validation: zero-guess enforcement when unit is omitted or quantity is flagged uncertain.
    total_kg = _parse_optional_decimal(
        raw_payload.get("total_kg"),
        quantum=_KG_QUANTUM,
        max_value=_MAX_HARVEST_KG,
        allow_zero=False,
        field_name="total_kg",
        ambiguity_flags=ambiguity_flags,
    )
    if not qty_unit_mentioned:
        if total_kg is not None:
            total_kg = None
        if "missing_quantity_unit" not in ambiguity_flags:
            ambiguity_flags.append("missing_quantity_unit")

    has_qty_ambiguity = any(
        any(tok in flag.lower() for tok in _QUANTITY_AMBIGUITY_TOKENS)
        for flag in ambiguity_flags
    )
    if has_qty_ambiguity and total_kg is not None and (
        any("range" in f.lower() or " or " in f.lower() or "uncertain" in f.lower() for f in ambiguity_flags)
    ):
        total_kg = None

    # Prices validation
    min_price = _parse_optional_decimal(
        raw_payload.get("min_acceptable_price_per_kg"),
        quantum=_INR_QUANTUM,
        max_value=_MAX_HARVEST_PRICE_INR,
        allow_zero=False,
        field_name="min_acceptable_price_per_kg",
        ambiguity_flags=ambiguity_flags,
    )
    fallback_price = _parse_optional_decimal(
        raw_payload.get("fallback_net_per_kg"),
        quantum=_INR_QUANTUM,
        max_value=_MAX_HARVEST_PRICE_INR,
        allow_zero=True,
        field_name="fallback_net_per_kg",
        ambiguity_flags=ambiguity_flags,
    )

    # District sanitization
    raw_district = raw_payload.get("district")
    district: str | None = None
    if isinstance(raw_district, str):
        cleaned_district = raw_district.strip()[:128]
        if cleaned_district:
            district = cleaned_district

    # Detected language normalization
    raw_lang = raw_payload.get("detected_language")
    if isinstance(raw_lang, str) and raw_lang in ("bn", "hi", "en", "mixed"):
        detected_language = raw_lang
    elif stt_detected_language_code:
        prefix = stt_detected_language_code.split("-", 1)[0].lower()
        detected_language = prefix if prefix in ("bn", "hi", "en") else "mixed"
    else:
        detected_language = "mixed"

    # Deterministic missing-required computation (never trust LLM missing-field list directly).
    missing_required: list[str] = []
    if flower_type is None:
        missing_required.append("flower_type")
    if not qty_unit_mentioned:
        missing_required.append("quantity_unit")
    if total_kg is None:
        missing_required.append("total_kg")
    if storage_condition is None:
        missing_required.append("storage_condition")
    if min_price is None:
        missing_required.append("min_acceptable_price_per_kg")

    optional_recommended: list[str] = []
    if district is None:
        optional_recommended.append("district")
    if fallback_price is None:
        optional_recommended.append("fallback_net_per_kg")

    return _NormalizedExtraction(
        draft=HarvestVoiceDraft(
            flower_type=flower_type,
            total_kg=total_kg,
            storage_condition=storage_condition,
            district=district,
            min_acceptable_price_per_kg=min_price,
            fallback_net_per_kg=fallback_price,
        ),
        detected_language=detected_language,
        quantity_unit_mentioned=qty_unit_mentioned,
        missing_required_fields=missing_required,
        optional_recommended_fields=optional_recommended,
        ambiguity_flags=ambiguity_flags,
    )


def _normalize_transcript_for_compare(text: str) -> str:
    return re.sub(r"[\s।,.!?]+", " ", text.strip()).lower()


def extract_harvest_from_audio(
    audio: ValidatedAudio,
    *,
    stt_primary: VoiceSTTClient,
    stt_fallback: VoiceSTTClient | None,
    extraction_client: VoiceExtractionClient,
    tts_client: VoiceTTSClient | None = None,
    language_hint: str = "auto",
    include_tts_confirmation: bool = True,
    tts_container: str = "mp3",
    stt_timeout_seconds: float = 12.0,
    extraction_timeout_seconds: float = 12.0,
    tts_timeout_seconds: float = 10.0,
    total_timeout_seconds: float = 30.0,
    clock: Callable[[], float] = time.monotonic,
) -> VoiceExtractionAssessment:
    """Run bounded BR01 pipeline: primary STT (+ optional Sarvam fallback) -> Groq draft -> Bengali TTS."""
    t_start = clock()
    deadline = t_start + max(2.0, float(total_timeout_seconds))

    primary_stt: STTResult | None = None
    primary_error: VoiceOperationError | None = None
    fallback_stt: STTResult | None = None
    fallback_used = False
    fallback_reason: str | None = None
    fallback_adopted = False

    # Stage 1: Primary Gnani Prisma v3 STT
    try:
        rem = deadline - clock()
        if rem <= 0.5:
            raise VoiceProviderUnavailableError("Voice request deadline exceeded.")
        primary_stt = stt_primary.transcribe(
            audio,
            language_hint=language_hint,
            keyterms=DOMAIN_KEYTERMS,
            timeout_seconds=min(stt_timeout_seconds, rem),
        )
    except VoiceOperationError as exc:
        primary_error = exc

    chosen_stt: STTResult | None = None
    if primary_stt is not None and is_usable_transcript(primary_stt.transcript):
        chosen_stt = primary_stt
    else:
        # Fallback trigger #1 / #2: primary provider failure or unusable transcript.
        fallback_reason = (
            "primary_provider_failure"
            if primary_error is not None
            else "unusable_primary_transcript"
        )
        if stt_fallback is not None:
            rem = deadline - clock()
            if rem > 1.5:
                fallback_used = True
                try:
                    fallback_stt = stt_fallback.transcribe(
                        audio,
                        language_hint=language_hint,
                        keyterms=DOMAIN_KEYTERMS,
                        timeout_seconds=min(stt_timeout_seconds, rem),
                    )
                except VoiceOperationError as fb_exc:
                    if primary_error is not None:
                        raise VoiceProviderUnavailableError(
                            f"Primary STT and fallback STT both failed ({fb_exc})."
                        ) from fb_exc
                    raise InvalidAudioUploadError(
                        "Audio transcription returned no usable speech and fallback failed."
                    ) from fb_exc

                if is_usable_transcript(fallback_stt.transcript):
                    chosen_stt = fallback_stt
                    fallback_adopted = True

        if chosen_stt is None:
            if primary_error is not None:
                raise primary_error
            raise InvalidAudioUploadError(
                "No intelligible speech detected in audio recording; please speak clearly and try again."
            )

    # Stage 2: Groq strict structured extraction on active STT transcript.
    rem = deadline - clock()
    if rem <= 0.5:
        raise VoiceProviderUnavailableError(
            "Total voice request time budget exceeded before structured extraction."
        )
    raw_extracted, extraction_latency_ms, extraction_model = extraction_client.extract_draft(
        chosen_stt.transcript,
        timeout_seconds=min(extraction_timeout_seconds, rem),
    )
    normalized = normalize_and_validate_extraction(
        raw_extracted,
        stt_detected_language_code=chosen_stt.detected_language_code,
    )

    # Fallback trigger #3: if primary Gnani STT succeeded with a usable transcript yet critical
    # harvest fields remain missing, try optional Sarvam fallback once within remaining time budget.
    if (
        not fallback_used
        and stt_fallback is not None
        and normalized.missing_required_fields
        and (deadline - clock()) > 4.0
    ):
        fallback_used = True
        fallback_reason = "unresolved_critical_fields"
        try:
            rem = deadline - clock()
            fallback_stt = stt_fallback.transcribe(
                audio,
                language_hint=language_hint,
                keyterms=DOMAIN_KEYTERMS,
                timeout_seconds=min(stt_timeout_seconds, rem - 1.5),
            )
            if (
                is_usable_transcript(fallback_stt.transcript)
                and _normalize_transcript_for_compare(fallback_stt.transcript)
                != _normalize_transcript_for_compare(chosen_stt.transcript)
            ):
                rem_ext = deadline - clock()
                if rem_ext > 1.5:
                    fb_raw, fb_ext_ms, fb_ext_model = extraction_client.extract_draft(
                        fallback_stt.transcript,
                        timeout_seconds=min(extraction_timeout_seconds, rem_ext),
                    )
                    fb_norm = normalize_and_validate_extraction(
                        fb_raw,
                        stt_detected_language_code=fallback_stt.detected_language_code,
                    )
                    extraction_latency_ms += fb_ext_ms
                    extraction_model = fb_ext_model
                    # Adopt fallback draft only if it resolves strictly more required fields without breaking unit safety.
                    if len(fb_norm.missing_required_fields) < len(
                        normalized.missing_required_fields
                    ):
                        chosen_stt = fallback_stt
                        normalized = fb_norm
                        fallback_adopted = True
        except VoiceOperationError:
            # Keep primary partial draft gracefully when secondary fallback attempt fails.
            pass

    confirmation_text_bn = render_confirmation_bn(
        normalized.draft,
        missing_required_fields=normalized.missing_required_fields,
        ambiguity_flags=normalized.ambiguity_flags,
    )
    confirmation_text_en = render_confirmation_en(
        normalized.draft,
        missing_required_fields=normalized.missing_required_fields,
        ambiguity_flags=normalized.ambiguity_flags,
    )

    # Stage 3: Spoken Bengali confirmation via Gnani TTS (non-blocking graceful fallback to text-only).
    tts_status = "skipped"
    confirmation_audio: ConfirmationAudioPayload | None = None
    if include_tts_confirmation and tts_client is not None:
        rem_tts = deadline - clock()
        if rem_tts >= 1.5:
            try:
                tts_res: TTSResult = tts_client.synthesize_speech(
                    confirmation_text_bn,
                    language="bn-IN",
                    container=tts_container,
                    timeout_seconds=min(tts_timeout_seconds, rem_tts),
                )
                tts_status = "ok"
                confirmation_audio = ConfirmationAudioPayload(
                    mime_type=tts_res.mime_type,
                    container=tts_res.container,
                    audio_base64=base64.b64encode(tts_res.audio_bytes).decode("ascii"),
                    byte_length=len(tts_res.audio_bytes),
                    provider_name=tts_res.provider_name,
                    provider_model=tts_res.provider_model,
                    voice=tts_res.voice,
                    latency_ms=tts_res.latency_ms,
                )
            except VoiceOperationError:
                tts_status = "unavailable"
        else:
            tts_status = "unavailable"

    total_latency_ms = round((clock() - t_start) * 1000.0, 2)
    return VoiceExtractionAssessment(
        transcript=chosen_stt.transcript,
        detected_language=normalized.detected_language,
        stt_provider=chosen_stt.provider_name,
        stt_model=chosen_stt.provider_model,
        stt_detected_language_code=chosen_stt.detected_language_code,
        fallback_used=fallback_used,
        fallback_reason=fallback_reason,
        fallback_adopted=fallback_adopted if fallback_used else None,
        extraction_model=extraction_model,
        audio_container=audio.detected_container,
        audio_duration_seconds=audio.duration_seconds,
        audio_byte_length=audio.byte_length,
        container_mismatch_corrected=audio.container_mismatch_corrected,
        draft=normalized.draft,
        quantity_unit_mentioned=normalized.quantity_unit_mentioned,
        missing_required_fields=normalized.missing_required_fields,
        optional_recommended_fields=normalized.optional_recommended_fields,
        ambiguity_flags=normalized.ambiguity_flags,
        ready_for_confirmation=(
            len(normalized.missing_required_fields) == 0
            and len(normalized.ambiguity_flags) == 0
        ),
        confirmation_text_bn=confirmation_text_bn,
        confirmation_text_en=confirmation_text_en,
        tts_status=tts_status,
        confirmation_audio=confirmation_audio,
        stt_latency_ms=(
            primary_stt.latency_ms if primary_stt is not None else chosen_stt.latency_ms
        ),
        fallback_stt_latency_ms=(
            fallback_stt.latency_ms if fallback_stt is not None else None
        ),
        extraction_latency_ms=round(extraction_latency_ms, 2),
        total_latency_ms=total_latency_ms,
        requires_farmer_confirmation=True,
        persisted=False,
    )
