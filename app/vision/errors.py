"""Domain exceptions for the Phase 2.2 2-Gate Vision Guard (BR02)."""

from __future__ import annotations


class VisionOperationError(Exception):
    """Base exception for vision inspection operations."""


class ImagePayloadTooLargeError(VisionOperationError):
    """Raised when an uploaded image exceeds the configured byte limit (`413`)."""


class InvalidImageUploadError(VisionOperationError):
    """Raised when an uploaded file fails MIME, magic-byte, decode, or dimension checks (`422`)."""


class VisionRateLimitExceededError(VisionOperationError):
    """Raised when a workspace exceeds the per-minute vision inspection quota (`429`)."""

    def __init__(self, message: str, *, retry_after_seconds: int = 60) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1, int(retry_after_seconds))


class VisionMalformedResponseError(VisionOperationError):
    """Raised when the upstream vision model returns malformed or schema-invalid output (`502`)."""


class VisionProviderUnavailableError(VisionOperationError):
    """Raised when the upstream vision provider times out, rejects auth, rate-limits, or errors (`503`)."""
