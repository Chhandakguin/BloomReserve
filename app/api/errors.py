"""HTTP error translation for transactional domain errors."""

from __future__ import annotations

from typing import NoReturn

from fastapi import HTTPException, status

from app.services.transactions import (
    ConflictOperationError,
    DomainOperationError,
    ForbiddenOperationError,
    NotFoundOperationError,
    ValidationOperationError,
)
from app.vision.errors import (
    ImagePayloadTooLargeError,
    InvalidImageUploadError,
    VisionMalformedResponseError,
    VisionOperationError,
    VisionProviderUnavailableError,
    VisionRateLimitExceededError,
)
from app.voice.errors import (
    AudioPayloadTooLargeError,
    InvalidAudioUploadError,
    VoiceMalformedResponseError,
    VoiceOperationError,
    VoiceProviderUnavailableError,
    VoiceRateLimitExceededError,
)


def raise_http_from_domain_error(exc: DomainOperationError) -> NoReturn:
    """Translate a `DomainOperationError` into the appropriate `HTTPException`."""
    if isinstance(exc, NotFoundOperationError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if isinstance(exc, ForbiddenOperationError):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    if isinstance(exc, ValidationOperationError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    if isinstance(exc, ConflictOperationError):
        detail: dict[str, object] = {"message": exc.message}
        if exc.proposal_status is not None:
            detail["proposal_status"] = exc.proposal_status
        if exc.reasons:
            detail["reasons"] = exc.reasons
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail) from exc
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
    ) from exc


def raise_http_from_vision_error(exc: VisionOperationError) -> NoReturn:
    """Translate a `VisionOperationError` into the appropriate `HTTPException`."""
    if isinstance(exc, ImagePayloadTooLargeError):
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from exc
    if isinstance(exc, InvalidImageUploadError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    if isinstance(exc, VisionRateLimitExceededError):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    if isinstance(exc, VisionMalformedResponseError):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    if isinstance(exc, VisionProviderUnavailableError):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=str(exc),
    ) from exc


def raise_http_from_voice_error(exc: VoiceOperationError) -> NoReturn:
    """Translate a `VoiceOperationError` into the appropriate `HTTPException`."""
    if isinstance(exc, AudioPayloadTooLargeError):
        raise HTTPException(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            detail=str(exc),
        ) from exc
    if isinstance(exc, InvalidAudioUploadError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            detail=str(exc),
        ) from exc
    if isinstance(exc, VoiceRateLimitExceededError):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=str(exc),
            headers={"Retry-After": str(exc.retry_after_seconds)},
        ) from exc
    if isinstance(exc, VoiceMalformedResponseError):
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=str(exc),
        ) from exc
    if isinstance(exc, VoiceProviderUnavailableError):
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=str(exc),
        ) from exc
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST,
        detail=str(exc),
    ) from exc
