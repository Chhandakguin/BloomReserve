"""Strict untrusted image upload validation, metadata stripping, and normalization (BR02, BR11)."""

from __future__ import annotations

import base64
from dataclasses import dataclass
import io
from typing import BinaryIO
import warnings

from fastapi import UploadFile
from PIL import Image, ImageOps, UnidentifiedImageError

from app.vision.errors import ImagePayloadTooLargeError, InvalidImageUploadError

_ALLOWED_DECLARED_MIMES: dict[str, str] = {
    "image/jpeg": "JPEG",
    "image/jpg": "JPEG",
    "image/png": "PNG",
    "image/webp": "WEBP",
}
_NORMALIZED_MAX_SIDE_PX = 640
_NORMALIZED_JPEG_QUALITY = 85
_READ_CHUNK_BYTES = 64 * 1024


@dataclass(frozen=True)
class ValidatedImage:
    """Validated, decoded, EXIF-stripped image ready for Vision API submission."""

    canonical_mime_type: str
    format_name: str
    width: int
    height: int
    original_byte_length: int
    normalized_jpeg_bytes: bytes

    @property
    def base64_data_url(self) -> str:
        encoded = base64.b64encode(self.normalized_jpeg_bytes).decode("ascii")
        return f"data:image/jpeg;base64,{encoded}"


def sniff_image_magic(raw_bytes: bytes) -> tuple[str, str]:
    """Verify binary header magic bytes and return `(canonical_mime_type, pillow_format)`."""
    if len(raw_bytes) < 12:
        raise InvalidImageUploadError(
            "Uploaded image is empty or truncated; upload a valid JPEG, PNG, or WEBP image."
        )
    if raw_bytes[:3] == b"\xff\xd8\xff":
        return "image/jpeg", "JPEG"
    if raw_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png", "PNG"
    if raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP":
        return "image/webp", "WEBP"
    raise InvalidImageUploadError(
        "Unsupported image content; only JPEG, PNG, and WEBP photographs are accepted."
    )


def read_stream_bytes_bounded(
    stream: BinaryIO,
    *,
    max_bytes: int,
) -> bytes:
    """Synchronously read at most `max_bytes + 1` bytes from a binary file stream."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = stream.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ImagePayloadTooLargeError(
                f"Image upload exceeds maximum allowed size of {max_bytes} bytes."
            )
        chunks.append(chunk)
    if total == 0:
        raise InvalidImageUploadError("Uploaded image file is empty.")
    return b"".join(chunks)


async def read_upload_bytes_bounded(
    upload_file: UploadFile,
    *,
    max_bytes: int,
) -> bytes:
    """Read at most `max_bytes + 1` bytes from `UploadFile` to prevent memory exhaustion."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await upload_file.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise ImagePayloadTooLargeError(
                f"Image upload exceeds maximum allowed size of {max_bytes} bytes."
            )
        chunks.append(chunk)
    if total == 0:
        raise InvalidImageUploadError("Uploaded image file is empty.")
    return b"".join(chunks)


def validate_and_normalize_image(
    raw_bytes: bytes,
    *,
    declared_content_type: str | None = None,
    max_bytes: int = 5 * 1024 * 1024,
    min_dimension_px: int = 64,
    max_dimension_px: int = 8192,
    max_pixels: int = 25_000_000,
) -> ValidatedImage:
    """Validate untrusted image bytes and re-encode into a clean EXIF-stripped RGB JPEG."""
    if not raw_bytes:
        raise InvalidImageUploadError("Uploaded image file is empty.")
    if len(raw_bytes) > max_bytes:
        raise ImagePayloadTooLargeError(
            f"Image upload exceeds maximum allowed size of {max_bytes} bytes."
        )

    canonical_mime, expected_format = sniff_image_magic(raw_bytes)

    if declared_content_type:
        base_ct = declared_content_type.split(";", 1)[0].strip().lower()
        if base_ct and base_ct != "application/octet-stream":
            mapped_format = _ALLOWED_DECLARED_MIMES.get(base_ct)
            if mapped_format is None:
                raise InvalidImageUploadError(
                    f"Unsupported image Content-Type {base_ct!r}; use image/jpeg, image/png, or image/webp."
                )
            if mapped_format != expected_format:
                raise InvalidImageUploadError(
                    f"Declared Content-Type {base_ct!r} does not match actual {expected_format} image content."
                )

    previous_max_pixels = Image.MAX_IMAGE_PIXELS
    Image.MAX_IMAGE_PIXELS = max_pixels
    try:
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("error", Image.DecompressionBombWarning)
                with Image.open(io.BytesIO(raw_bytes)) as img:
                    actual_format = (img.format or "").upper()
                    if actual_format != expected_format:
                        raise InvalidImageUploadError(
                            "Image header format does not match decoded image stream."
                        )
                    if getattr(img, "is_animated", False) or getattr(img, "n_frames", 1) != 1:
                        raise InvalidImageUploadError(
                            "Animated or multi-frame images are not permitted; upload a single photograph."
                        )

                    width, height = img.size
                    if width < min_dimension_px or height < min_dimension_px:
                        raise InvalidImageUploadError(
                            f"Image dimensions ({width}x{height}) are below minimum {min_dimension_px}x{min_dimension_px} px."
                        )
                    if width > max_dimension_px or height > max_dimension_px:
                        raise InvalidImageUploadError(
                            f"Image dimensions ({width}x{height}) exceed maximum {max_dimension_px}x{max_dimension_px} px."
                        )
                    if width * height > max_pixels:
                        raise InvalidImageUploadError(
                            f"Image pixel count ({width * height}) exceeds maximum {max_pixels} pixels."
                        )

                    # Force full pixel decode to catch truncated or corrupt streams before provider call.
                    img.load()
                    transposed = ImageOps.exif_transpose(img)
                    assert transposed is not None
                    orig_w, orig_h = transposed.size
                    if (
                        orig_w < min_dimension_px
                        or orig_h < min_dimension_px
                        or orig_w > max_dimension_px
                        or orig_h > max_dimension_px
                    ):
                        raise InvalidImageUploadError(
                            f"Oriented image dimensions ({orig_w}x{orig_h}) are outside allowed bounds."
                        )

                    # Convert to clean RGB pixel buffer without copying untrusted EXIF/XMP/comment metadata.
                    if transposed.mode in ("RGBA", "LA") or (
                        transposed.mode == "P" and "transparency" in transposed.info
                    ):
                        rgba = transposed.convert("RGBA")
                        clean_rgb = Image.new("RGB", rgba.size, (255, 255, 255))
                        clean_rgb.paste(rgba, mask=rgba.split()[3])
                    else:
                        raw_rgb = transposed.convert("RGB")
                        clean_rgb = Image.new("RGB", raw_rgb.size)
                        clean_rgb.paste(raw_rgb)

                    if max(clean_rgb.size) > _NORMALIZED_MAX_SIDE_PX:
                        clean_rgb.thumbnail(
                            (_NORMALIZED_MAX_SIDE_PX, _NORMALIZED_MAX_SIDE_PX),
                            Image.Resampling.LANCZOS,
                        )

                    out_buf = io.BytesIO()
                    clean_rgb.save(
                        out_buf,
                        format="JPEG",
                        quality=_NORMALIZED_JPEG_QUALITY,
                        optimize=True,
                    )
                    normalized_bytes = out_buf.getvalue()
        except InvalidImageUploadError:
            raise
        except (Image.DecompressionBombError, Image.DecompressionBombWarning) as exc:
            raise InvalidImageUploadError(
                "Image exceeds safe pixel decompression limits."
            ) from exc
        except (UnidentifiedImageError, OSError, ValueError, SyntaxError) as exc:
            raise InvalidImageUploadError(
                "Corrupt or unreadable image data; upload a valid JPEG, PNG, or WEBP photograph."
            ) from exc
    finally:
        Image.MAX_IMAGE_PIXELS = previous_max_pixels

    return ValidatedImage(
        canonical_mime_type=canonical_mime,
        format_name=expected_format,
        width=orig_w,
        height=orig_h,
        original_byte_length=len(raw_bytes),
        normalized_jpeg_bytes=normalized_bytes,
    )
