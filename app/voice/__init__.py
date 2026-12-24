"""Phase 2.4 BR01 Voice Intake module: audio validation, STT fallback, Groq extraction, and Bengali TTS."""

from app.voice.audio_validation import (
    ValidatedAudio,
    read_audio_stream_bounded,
    sniff_audio_container,
    validate_and_normalize_audio,
)
from app.voice.errors import (
    AudioPayloadTooLargeError,
    InvalidAudioUploadError,
    VoiceMalformedResponseError,
    VoiceOperationError,
    VoiceProviderUnavailableError,
    VoiceRateLimitExceededError,
)
from app.voice.extractor import (
    ConfirmationAudioPayload,
    HarvestVoiceDraft,
    VoiceExtractionAssessment,
    extract_harvest_from_audio,
    is_usable_transcript,
    normalize_and_validate_extraction,
    render_confirmation_bn,
    render_confirmation_en,
)
from app.voice.providers import (
    DOMAIN_KEYTERMS,
    GnaniVoiceClient,
    GroqExtractionClient,
    ProviderPacer,
    STTResult,
    SarvamSTTClient,
    TTSResult,
    VoiceExtractionClient,
    VoiceSTTClient,
    VoiceTTSClient,
)

__all__ = [
    "AudioPayloadTooLargeError",
    "ConfirmationAudioPayload",
    "DOMAIN_KEYTERMS",
    "GnaniVoiceClient",
    "GroqExtractionClient",
    "HarvestVoiceDraft",
    "InvalidAudioUploadError",
    "ProviderPacer",
    "STTResult",
    "SarvamSTTClient",
    "TTSResult",
    "ValidatedAudio",
    "VoiceExtractionAssessment",
    "VoiceExtractionClient",
    "VoiceMalformedResponseError",
    "VoiceOperationError",
    "VoiceProviderUnavailableError",
    "VoiceRateLimitExceededError",
    "VoiceSTTClient",
    "VoiceTTSClient",
    "extract_harvest_from_audio",
    "is_usable_transcript",
    "normalize_and_validate_extraction",
    "read_audio_stream_bounded",
    "render_confirmation_bn",
    "render_confirmation_en",
    "sniff_audio_container",
    "validate_and_normalize_audio",
]
