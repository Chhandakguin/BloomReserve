"""Phase 2.2 2-Gate Observational Vision Guard package (BR02)."""

from app.vision.errors import (
    ImagePayloadTooLargeError,
    InvalidImageUploadError,
    VisionMalformedResponseError,
    VisionOperationError,
    VisionProviderUnavailableError,
    VisionRateLimitExceededError,
)
from app.vision.guard import (
    GroqVisionClient,
    VISION_SYSTEM_PROMPT,
    VISION_USER_PROMPT,
    VisionAssessment,
    VisionModelClient,
    evaluate_vision_gates,
    inspect_validated_image,
)
from app.vision.image_validation import (
    ValidatedImage,
    read_stream_bytes_bounded,
    read_upload_bytes_bounded,
    sniff_image_magic,
    validate_and_normalize_image,
)
from app.vision.localization import (
    CONTROLLED_VISUAL_CUES,
    FLOWER_NAME_BN,
    FLOWER_NAME_EN,
    assert_no_forbidden_claims,
    contains_forbidden_claim,
    render_visual_notes,
)
from app.vision.rate_limit import SlidingWindowRateLimiter

__all__ = [
    "CONTROLLED_VISUAL_CUES",
    "FLOWER_NAME_BN",
    "FLOWER_NAME_EN",
    "GroqVisionClient",
    "ImagePayloadTooLargeError",
    "InvalidImageUploadError",
    "SlidingWindowRateLimiter",
    "VISION_SYSTEM_PROMPT",
    "VISION_USER_PROMPT",
    "ValidatedImage",
    "VisionAssessment",
    "VisionMalformedResponseError",
    "VisionModelClient",
    "VisionOperationError",
    "VisionProviderUnavailableError",
    "VisionRateLimitExceededError",
    "assert_no_forbidden_claims",
    "contains_forbidden_claim",
    "evaluate_vision_gates",
    "inspect_validated_image",
    "read_stream_bytes_bounded",
    "read_upload_bytes_bounded",
    "render_visual_notes",
    "sniff_image_magic",
    "validate_and_normalize_image",
]
