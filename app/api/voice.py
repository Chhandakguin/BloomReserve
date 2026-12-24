"""Voice intake endpoints (`POST /api/voice/stt-extract` for BR01)."""

from __future__ import annotations

import base64
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile, status
from sqlalchemy.orm import Session

from app.api.errors import raise_http_from_voice_error
from app.api.schemas import (
    HarvestVoiceDraftSchema,
    VoiceConfirmationAudioSchema,
    VoiceSTTExtractResponse,
    VoiceTTSRequest,
    VoiceTTSResponse,
)
from app.auth.dependencies import (
    assert_workspace_access,
    get_app_settings,
    require_farmer,
)
from app.auth.tokens import SessionContext
from app.config import Settings
from app.db.models import RecoveryProposal, RecoveryProposalStatus
from app.db.session import get_db
from app.optimizer import (
    EffectiveProposalStatus,
    build_spoken_explanation_for_proposal,
    resolve_effective_proposal_status,
    resolve_proposal_explanations,
)
from app.vision.rate_limit import SlidingWindowRateLimiter
from app.voice import (
    GnaniVoiceClient,
    GroqExtractionClient,
    ProviderPacer,
    SarvamSTTClient,
    VoiceExtractionClient,
    VoiceMalformedResponseError,
    VoiceOperationError,
    VoiceProviderUnavailableError,
    VoiceRateLimitExceededError,
    VoiceSTTClient,
    VoiceTTSClient,
    extract_harvest_from_audio,
    read_audio_stream_bounded,
    validate_and_normalize_audio,
)

router = APIRouter(prefix="/api/voice", tags=["voice"])

_FALLBACK_VOICE_LIMITER = SlidingWindowRateLimiter()
_FALLBACK_GNANI_PACER = ProviderPacer(min_interval_seconds=1.05)


def get_voice_rate_limiter(request: Request) -> SlidingWindowRateLimiter:
    """Resolve app-scoped per-workspace voice rate limiter."""
    limiter: SlidingWindowRateLimiter | None = getattr(
        request.app.state, "voice_rate_limiter", None
    )
    return limiter if limiter is not None else _FALLBACK_VOICE_LIMITER


def get_gnani_pacer(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> ProviderPacer:
    """Resolve app-scoped Gnani 1 RPS pacer shared across STT and TTS requests."""
    pacer: ProviderPacer | None = getattr(request.app.state, "gnani_pacer", None)
    if pacer is not None:
        return pacer
    return _FALLBACK_GNANI_PACER


def get_stt_primary_client(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> VoiceSTTClient:
    """Resolve injected primary STT client or default `GnaniVoiceClient`."""
    injected: VoiceSTTClient | None = getattr(
        request.app.state, "stt_primary_client", None
    )
    if injected is not None:
        return injected
    return GnaniVoiceClient.from_settings(
        settings, pacer=get_gnani_pacer(request, settings)
    )


def get_stt_fallback_client(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> VoiceSTTClient | None:
    """Resolve injected fallback STT client or optional `SarvamSTTClient` when configured."""
    if getattr(request.app.state, "stt_fallback_client_set", False):
        return getattr(request.app.state, "stt_fallback_client", None)
    client = SarvamSTTClient.from_settings(settings)
    return client if client.is_configured else None


def get_voice_extraction_client(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> VoiceExtractionClient:
    """Resolve injected extraction client or default `GroqExtractionClient`."""
    injected: VoiceExtractionClient | None = getattr(
        request.app.state, "voice_extraction_client", None
    )
    if injected is not None:
        return injected
    return GroqExtractionClient.from_settings(settings)


def get_tts_client(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> VoiceTTSClient | None:
    """Resolve injected TTS client or default `GnaniVoiceClient`."""
    if getattr(request.app.state, "tts_client_set", False):
        return getattr(request.app.state, "tts_client", None)
    return GnaniVoiceClient.from_settings(
        settings, pacer=get_gnani_pacer(request, settings)
    )


@router.post(
    "/stt-extract",
    response_model=VoiceSTTExtractResponse,
    status_code=status.HTTP_200_OK,
)
def voice_stt_extract(
    request: Request,
    audio: UploadFile = File(...),
    language_hint: Literal["auto", "bn", "hi", "en", "mixed"] = Form(default="auto"),
    include_tts_confirmation: bool = Form(default=True),
    tts_container: Literal["mp3", "wav"] = Form(default="mp3"),
    session_ctx: SessionContext = Depends(require_farmer),
    settings: Settings = Depends(get_app_settings),
    rate_limiter: SlidingWindowRateLimiter = Depends(get_voice_rate_limiter),
) -> VoiceSTTExtractResponse:
    """Transcribe farmer speech, extract editable harvest draft, and synthesize Bengali confirmation.

    Draft-only contract: never creates or modifies `HarvestLot` rows automatically; farmers
    confirm/edit the draft and persist explicitly via `POST /api/harvests`.
    """
    try:
        raw_bytes = read_audio_stream_bounded(
            audio.file,
            max_bytes=settings.voice_max_audio_bytes,
        )
        validated_audio = validate_and_normalize_audio(
            raw_bytes,
            declared_content_type=audio.content_type,
            declared_filename=audio.filename,
            max_bytes=settings.voice_max_audio_bytes,
            max_duration_seconds=settings.voice_max_duration_seconds,
        )
        rate_limiter.check_and_record(
            session_ctx.workspace_id,
            max_requests=settings.voice_rate_limit_per_minute,
            global_max_requests=settings.voice_global_rate_limit_per_minute,
            error_factory=lambda msg, retry: VoiceRateLimitExceededError(
                msg, retry_after_seconds=retry
            ),
            limit_label="Voice intake",
        )

        override_primary = request.app.dependency_overrides.get(get_stt_primary_client)
        stt_primary = (
            override_primary()
            if override_primary is not None
            else get_stt_primary_client(request, settings)
        )
        override_fallback = request.app.dependency_overrides.get(get_stt_fallback_client)
        stt_fallback = (
            override_fallback()
            if override_fallback is not None
            else get_stt_fallback_client(request, settings)
        )
        override_extract = request.app.dependency_overrides.get(
            get_voice_extraction_client
        )
        extraction_client = (
            override_extract()
            if override_extract is not None
            else get_voice_extraction_client(request, settings)
        )
        override_tts = request.app.dependency_overrides.get(get_tts_client)
        tts_client = (
            override_tts()
            if override_tts is not None
            else get_tts_client(request, settings)
        )

        assessment = extract_harvest_from_audio(
            validated_audio,
            stt_primary=stt_primary,
            stt_fallback=stt_fallback,
            extraction_client=extraction_client,
            tts_client=tts_client,
            language_hint=language_hint,
            include_tts_confirmation=include_tts_confirmation,
            tts_container=tts_container,
            stt_timeout_seconds=settings.voice_stt_timeout_seconds,
            extraction_timeout_seconds=settings.voice_extraction_timeout_seconds,
            tts_timeout_seconds=settings.voice_tts_timeout_seconds,
            total_timeout_seconds=settings.voice_total_timeout_seconds,
        )
    except VoiceOperationError as exc:
        raise_http_from_voice_error(exc)

    audio_schema = (
        VoiceConfirmationAudioSchema(
            mime_type=assessment.confirmation_audio.mime_type,
            container=assessment.confirmation_audio.container,  # type: ignore[arg-type]
            audio_base64=assessment.confirmation_audio.audio_base64,
            byte_length=assessment.confirmation_audio.byte_length,
            provider_name=assessment.confirmation_audio.provider_name,
            provider_model=assessment.confirmation_audio.provider_model,
            voice=assessment.confirmation_audio.voice,
            latency_ms=assessment.confirmation_audio.latency_ms,
        )
        if assessment.confirmation_audio is not None
        else None
    )

    return VoiceSTTExtractResponse(
        transcript=assessment.transcript,
        detected_language=assessment.detected_language,  # type: ignore[arg-type]
        stt_provider=assessment.stt_provider,
        stt_model=assessment.stt_model,
        stt_detected_language_code=assessment.stt_detected_language_code,
        fallback_used=assessment.fallback_used,
        fallback_reason=assessment.fallback_reason,
        fallback_adopted=assessment.fallback_adopted,
        extraction_model=assessment.extraction_model,
        audio_container=assessment.audio_container,
        audio_duration_seconds=assessment.audio_duration_seconds,
        audio_byte_length=assessment.audio_byte_length,
        container_mismatch_corrected=assessment.container_mismatch_corrected,
        draft=HarvestVoiceDraftSchema(
            flower_type=assessment.draft.flower_type,
            total_kg=assessment.draft.total_kg,
            storage_condition=assessment.draft.storage_condition,
            district=assessment.draft.district,
            min_acceptable_price_per_kg=assessment.draft.min_acceptable_price_per_kg,
            fallback_net_per_kg=assessment.draft.fallback_net_per_kg,
        ),
        quantity_unit_mentioned=assessment.quantity_unit_mentioned,
        missing_required_fields=assessment.missing_required_fields,
        optional_recommended_fields=assessment.optional_recommended_fields,
        ambiguity_flags=assessment.ambiguity_flags,
        ready_for_confirmation=assessment.ready_for_confirmation,
        confirmation_text_bn=assessment.confirmation_text_bn,
        confirmation_text_en=assessment.confirmation_text_en,
        tts_status=assessment.tts_status,  # type: ignore[arg-type]
        confirmation_audio=audio_schema,
        stt_latency_ms=assessment.stt_latency_ms,
        fallback_stt_latency_ms=assessment.fallback_stt_latency_ms,
        extraction_latency_ms=assessment.extraction_latency_ms,
        total_latency_ms=assessment.total_latency_ms,
        requires_farmer_confirmation=True,
        persisted=False,
    )


@router.post(
    "/tts",
    response_model=VoiceTTSResponse,
    status_code=status.HTTP_200_OK,
)
def synthesize_voice_explanation(
    request: Request,
    payload: VoiceTTSRequest,
    session_ctx: SessionContext = Depends(require_farmer),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    rate_limiter: SlidingWindowRateLimiter = Depends(get_voice_rate_limiter),
) -> VoiceTTSResponse:
    """Synthesize authenticated Bengali (or Hindi) audio via Gnani Timbre v3 with text fallback (BR12)."""
    full_text: str | None = payload.text
    spoken_text: str | None = payload.text
    api_proposal_status: RecoveryProposalStatus | Literal["expired"] | None = None
    if payload.proposal_id is not None:
        proposal = db.get(RecoveryProposal, payload.proposal_id)
        if proposal is None:
            db.rollback()
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Recovery proposal not found",
            )
        try:
            assert_workspace_access(session_ctx, proposal.workspace_id)
        except HTTPException:
            db.rollback()
            raise
        # Resolve effective proposal status ONCE so `proposal_status`, `text`, and `spoken_text`
        # always agree even at the exact expiration boundary.
        eff_status: EffectiveProposalStatus = resolve_effective_proposal_status(proposal)
        api_proposal_status = (
            "expired" if eff_status == "expired" else RecoveryProposalStatus(eff_status)
        )
        resolved_expl = resolve_proposal_explanations(
            proposal, effective_status=eff_status
        )
        if payload.language == "hi-IN":
            full_text = resolved_expl.explanation_hi
        else:
            full_text = resolved_expl.explanation_bn
        spoken_text = build_spoken_explanation_for_proposal(
            proposal, language=payload.language, effective_status=eff_status
        )
        # Release any DB read transaction strictly before external TTS I/O.
        db.rollback()

    assert full_text is not None and spoken_text is not None

    try:
        rate_limiter.check_and_record(
            session_ctx.workspace_id,
            max_requests=settings.voice_rate_limit_per_minute,
            global_max_requests=settings.voice_global_rate_limit_per_minute,
            error_factory=lambda msg, retry: VoiceRateLimitExceededError(
                msg, retry_after_seconds=retry
            ),
            limit_label="Voice TTS",
        )
    except VoiceOperationError as exc:
        raise_http_from_voice_error(exc)

    override_tts = request.app.dependency_overrides.get(get_tts_client)
    tts_client = (
        override_tts()
        if override_tts is not None
        else get_tts_client(request, settings)
    )
    if tts_client is None:
        return VoiceTTSResponse(
            proposal_id=payload.proposal_id,
            proposal_status=api_proposal_status,
            language=payload.language,
            text=full_text,
            spoken_text=spoken_text,
            tts_status="unavailable",
            fallback_to_text=True,
            fallback_reason="tts_disabled",
            audio=None,
        )

    try:
        tts_res = tts_client.synthesize_speech(
            spoken_text,
            language=payload.language,
            container=payload.container,
            timeout_seconds=settings.voice_tts_timeout_seconds,
        )
    except VoiceMalformedResponseError:
        return VoiceTTSResponse(
            proposal_id=payload.proposal_id,
            proposal_status=api_proposal_status,
            language=payload.language,
            text=full_text,
            spoken_text=spoken_text,
            tts_status="unavailable",
            fallback_to_text=True,
            fallback_reason="malformed_tts_audio",
            audio=None,
        )
    except VoiceOperationError:
        return VoiceTTSResponse(
            proposal_id=payload.proposal_id,
            proposal_status=api_proposal_status,
            language=payload.language,
            text=full_text,
            spoken_text=spoken_text,
            tts_status="unavailable",
            fallback_to_text=True,
            fallback_reason="provider_unavailable",
            audio=None,
        )

    return VoiceTTSResponse(
        proposal_id=payload.proposal_id,
        proposal_status=api_proposal_status,
        language=payload.language,
        text=full_text,
        spoken_text=spoken_text,
        tts_status="ok",
        fallback_to_text=False,
        fallback_reason=None,
        audio=VoiceConfirmationAudioSchema(
            mime_type=tts_res.mime_type,
            container=tts_res.container,  # type: ignore[arg-type]
            audio_base64=base64.b64encode(tts_res.audio_bytes).decode("ascii"),
            byte_length=len(tts_res.audio_bytes),
            provider_name=tts_res.provider_name,
            provider_model=tts_res.provider_model,
            voice=tts_res.voice,
            latency_ms=tts_res.latency_ms,
        ),
    )
