"""Domain exceptions for Phase 2.4 voice intake (`BR01`) and speech synthesis."""

from __future__ import annotations


class VoiceOperationError(Exception):
    """Base exception for voice intake and speech operations."""


class AudioPayloadTooLargeError(VoiceOperationError):
    """Raised when an uploaded audio file exceeds the configured byte limit (`413`)."""


class InvalidAudioUploadError(VoiceOperationError):
    """Raised when an uploaded audio file fails magic-byte, container, or duration checks (`422`)."""


class VoiceRateLimitExceededError(VoiceOperationError):
    """Raised when a workspace exceeds the per-minute voice quota (`429`)."""

    def __init__(self, message: str, *, retry_after_seconds: int = 60) -> None:
        super().__init__(message)
        self.retry_after_seconds = max(1, int(retry_after_seconds))


class VoiceMalformedResponseError(VoiceOperationError):
    """Raised when an upstream STT/extraction provider returns malformed output (`502`)."""


class VoiceProviderUnavailableError(VoiceOperationError):
    """Raised when required upstream STT or extraction providers are unavailable (`503`)."""
