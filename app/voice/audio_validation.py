"""Strict untrusted audio upload validation, magic-byte container normalization, and duration checks."""

from __future__ import annotations

from dataclasses import dataclass
import io
import math
import struct
from typing import BinaryIO
import wave

from app.voice.errors import AudioPayloadTooLargeError, InvalidAudioUploadError

_READ_CHUNK_BYTES = 64 * 1024

_ALLOWED_DECLARED_AUDIO_TYPES = frozenset(
    {
        "audio/wav",
        "audio/x-wav",
        "audio/wave",
        "audio/vnd.wave",
        "audio/webm",
        "video/webm",
        "audio/ogg",
        "application/ogg",
        "audio/opus",
        "audio/flac",
        "audio/x-flac",
        "audio/mpeg",
        "audio/mp3",
        "audio/mp4",
        "audio/m4a",
        "audio/x-m4a",
        "audio/aac",
        "audio/3gpp",
        "video/mp4",
        "video/3gpp",
        "application/octet-stream",
    }
)

_CONTAINER_SPECS: dict[str, tuple[str, str, str]] = {
    # container -> (canonical_filename, canonical_mime_type, sarvam_codec)
    "wav": ("recording.wav", "audio/wav", "wav"),
    "mp4": ("recording.m4a", "audio/mp4", "x-m4a"),
    "webm": ("recording.webm", "audio/webm", "webm"),
    "ogg": ("recording.ogg", "audio/ogg", "ogg"),
    "flac": ("recording.flac", "audio/flac", "flac"),
    "mp3": ("recording.mp3", "audio/mpeg", "mp3"),
}

_MP4_ALLOWED_BRANDS = frozenset(
    {
        "3gp4",
        "3gp5",
        "3gp6",
        "3g2a",
        "isom",
        "iso2",
        "mp41",
        "mp42",
        "M4A ",
        "M4B ",
        "f4v ",
        "qt  ",
    }
)

# MPEG Audio Version -> Sample rates (Hz)
_MPEG_SAMPLE_RATES: dict[int, tuple[int, int, int]] = {
    3: (44100, 48000, 32000),  # MPEG 1
    2: (22050, 24000, 16000),  # MPEG 2
    0: (11025, 12000, 8000),   # MPEG 2.5
}

# (mpeg_version == 1 vs 2/2.5, layer) -> bitrate table (kbps, index 1..14)
_MPEG_BITRATES_V1_L3 = (0, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320)
_MPEG_BITRATES_V1_L2 = (0, 32, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320, 384)
_MPEG_BITRATES_V1_L1 = (0, 32, 64, 96, 128, 160, 192, 224, 256, 288, 320, 352, 384, 416, 448)
_MPEG_BITRATES_V2_L23 = (0, 8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160)
_MPEG_BITRATES_V2_L1 = (0, 32, 48, 56, 64, 80, 96, 112, 128, 144, 160, 176, 192, 224, 256)


@dataclass(frozen=True)
class ValidatedAudio:
    """Validated in-memory farmer audio recording ready for STT submission."""

    detected_container: str
    canonical_filename: str
    canonical_mime_type: str
    sarvam_codec: str
    byte_length: int
    duration_seconds: float | None
    sample_rate_hz: int | None
    channels: int | None
    declared_mime_type: str | None
    container_mismatch_corrected: bool
    raw_bytes: bytes


def read_audio_stream_bounded(
    stream: BinaryIO,
    *,
    max_bytes: int,
) -> bytes:
    """Synchronously read at most `max_bytes` bytes from an uploaded audio stream."""
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = stream.read(_READ_CHUNK_BYTES)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise AudioPayloadTooLargeError(
                f"Audio upload exceeds maximum allowed size of {max_bytes} bytes."
            )
        chunks.append(chunk)
    if total == 0:
        raise InvalidAudioUploadError("Uploaded audio file is empty.")
    return b"".join(chunks)


def _is_mpeg_sync_header(raw_bytes: bytes, offset: int) -> bool:
    if offset + 4 > len(raw_bytes):
        return False
    b0, b1, b2 = raw_bytes[offset], raw_bytes[offset + 1], raw_bytes[offset + 2]
    if b0 != 0xFF or (b1 & 0xE0) != 0xE0:
        return False
    ver = (b1 >> 3) & 0x03
    layer = (b1 >> 1) & 0x03
    br_idx = (b2 >> 4) & 0x0F
    sr_idx = (b2 >> 2) & 0x03
    return ver != 1 and layer != 0 and br_idx not in (0, 15) and sr_idx != 3


def sniff_audio_container(raw_bytes: bytes) -> str:
    """Inspect magic bytes of untrusted audio bytes and return canonical container key."""
    if len(raw_bytes) < 16:
        raise InvalidAudioUploadError(
            "Uploaded audio file is empty or truncated; record a valid audio clip."
        )
    head = raw_bytes[:16]

    if head[:4] == b"RIFF" and head[8:12] == b"WAVE":
        return "wav"
    if head[4:8] == b"ftyp":
        return "mp4"
    if head[:4] == b"\x1a\x45\xdf\xa3":
        return "webm"
    if head[:4] == b"OggS":
        return "ogg"
    if head[:4] == b"fLaC":
        return "flac"
    if head[:3] == b"ID3" or _is_mpeg_sync_header(raw_bytes, 0):
        return "mp3"

    raise InvalidAudioUploadError(
        "Unsupported audio content; supported formats are WAV, MP4/M4A/3GP, WebM, OGG, FLAC, and MP3."
    )


_WAV_READ_CHUNK_FRAMES = 4096


def _parse_wav_metadata(raw_bytes: bytes) -> tuple[float, int, int]:
    try:
        with wave.open(io.BytesIO(raw_bytes), "rb") as wf:
            channels = wf.getnchannels()
            sample_rate = wf.getframerate()
            sample_width = wf.getsampwidth()
            frames = wf.getnframes()

            if channels <= 0 or sample_rate <= 0 or sample_width <= 0 or frames <= 0:
                raise InvalidAudioUploadError(
                    "WAV audio contains zero playable audio frames or invalid sample rate."
                )

            frame_size = channels * sample_width
            expected_pcm_bytes = frames * frame_size
            if expected_pcm_bytes > len(raw_bytes):
                raise InvalidAudioUploadError(
                    "Truncated WAV audio stream: declared PCM frame data exceeds uploaded file size."
                )

            actual_pcm_bytes = 0
            remaining_frames = frames
            while remaining_frames > 0:
                to_read = min(_WAV_READ_CHUNK_FRAMES, remaining_frames)
                chunk = wf.readframes(to_read)
                if not chunk:
                    break
                actual_pcm_bytes += len(chunk)
                remaining_frames -= to_read

            if actual_pcm_bytes < expected_pcm_bytes:
                raise InvalidAudioUploadError(
                    "Truncated WAV audio stream: available PCM audio bytes are fewer than declared frames."
                )
    except InvalidAudioUploadError:
        raise
    except (wave.Error, EOFError, struct.error) as exc:
        raise InvalidAudioUploadError("Corrupt or unreadable WAV audio stream.") from exc

    duration = frames / float(sample_rate)
    return duration, sample_rate, channels


def _parse_mp4_metadata(raw_bytes: bytes) -> tuple[float, int | None, int | None]:
    total_len = len(raw_bytes)
    brand = raw_bytes[8:12].decode("latin1", "replace")
    if brand not in _MP4_ALLOWED_BRANDS:
        # Allow any printable ASCII brand only if a valid moov/mvhd/trak exists below,
        # rejecting completely bogus files early when obviously binary/corrupt.
        if not brand.isascii() or not all(32 <= ord(ch) < 127 for ch in brand):
            raise InvalidAudioUploadError("Invalid MP4/M4A/3GP ftyp container brand.")

    def _iter_boxes(start: int, end: int) -> list[tuple[bytes, int, int]]:
        boxes: list[tuple[bytes, int, int]] = []
        pos = start
        while pos + 8 <= end:
            box_size, box_type = struct.unpack(">I4s", raw_bytes[pos : pos + 8])
            hdr_len = 8
            if box_size == 1:
                if pos + 16 > end:
                    raise InvalidAudioUploadError("Truncated 64-bit MP4 box header.")
                box_size = struct.unpack(">Q", raw_bytes[pos + 8 : pos + 16])[0]
                hdr_len = 16
            elif box_size == 0:
                box_size = end - pos
            if box_size < hdr_len or pos + box_size > end:
                raise InvalidAudioUploadError("Malformed MP4/M4A/3GP box layout.")
            boxes.append((box_type, pos + hdr_len, pos + box_size))
            pos += box_size
        return boxes

    top_boxes = _iter_boxes(0, total_len)
    moov_box = next((b for b in top_boxes if b[0] == b"moov"), None)
    if moov_box is None:
        raise InvalidAudioUploadError("Corrupt MP4/M4A/3GP audio: missing moov header box.")

    moov_children = _iter_boxes(moov_box[1], moov_box[2])
    mvhd_box = next((b for b in moov_children if b[0] == b"mvhd"), None)
    has_trak = any(b[0] == b"trak" for b in moov_children)
    if mvhd_box is None or not has_trak:
        raise InvalidAudioUploadError(
            "Corrupt MP4/M4A/3GP audio: missing movie header or audio track."
        )

    mvhd_payload = raw_bytes[mvhd_box[1] : mvhd_box[2]]
    if len(mvhd_payload) < 20:
        raise InvalidAudioUploadError("Truncated MP4 mvhd duration header.")
    version = mvhd_payload[0]
    if version == 0:
        timescale, duration_units = struct.unpack(">II", mvhd_payload[12:20])
    elif version == 1:
        if len(mvhd_payload) < 32:
            raise InvalidAudioUploadError("Truncated 64-bit MP4 mvhd duration header.")
        timescale, duration_units = struct.unpack(">IQ", mvhd_payload[20:32])
    else:
        raise InvalidAudioUploadError("Unsupported MP4 mvhd box version.")

    if timescale <= 0 or duration_units <= 0:
        raise InvalidAudioUploadError(
            "MP4/M4A/3GP recording has zero duration or invalid timescale."
        )
    return duration_units / float(timescale), None, None


def _read_ebml_vint_id(buf: bytes, pos: int) -> tuple[int, int]:
    if pos >= len(buf):
        raise InvalidAudioUploadError("Unexpected EOF while reading WebM EBML ID.")
    first = buf[pos]
    if first == 0:
        raise InvalidAudioUploadError("Invalid zero WebM EBML ID.")
    width = 1
    mask = 0x80
    while (first & mask) == 0:
        width += 1
        mask >>= 1
        if width > 4:
            raise InvalidAudioUploadError("Invalid WebM EBML ID width.")
    if pos + width > len(buf):
        raise InvalidAudioUploadError("Truncated WebM EBML ID.")
    val = int.from_bytes(buf[pos : pos + width], "big")
    return val, pos + width


def _read_ebml_vint_size(buf: bytes, pos: int) -> tuple[int | None, int]:
    if pos >= len(buf):
        raise InvalidAudioUploadError("Unexpected EOF while reading WebM EBML size.")
    first = buf[pos]
    if first == 0:
        raise InvalidAudioUploadError("Invalid zero WebM EBML size width.")
    width = 1
    mask = 0x80
    while (first & mask) == 0:
        width += 1
        mask >>= 1
        if width > 8:
            raise InvalidAudioUploadError("Invalid WebM EBML size width.")
    if pos + width > len(buf):
        raise InvalidAudioUploadError("Truncated WebM EBML size.")
    raw = bytearray(buf[pos : pos + width])
    raw[0] &= mask - 1
    val = int.from_bytes(raw, "big")
    max_val = (1 << (7 * width)) - 1
    return (None if val == max_val else val), pos + width


def _parse_webm_metadata(raw_bytes: bytes) -> tuple[float | None, int | None, int | None]:
    pos = 0
    ebml_id, pos = _read_ebml_vint_id(raw_bytes, pos)
    if ebml_id != 0x1A45DFA3:
        raise InvalidAudioUploadError("Invalid WebM EBML root header.")
    ebml_size, pos = _read_ebml_vint_size(raw_bytes, pos)
    if ebml_size is None or pos + ebml_size > len(raw_bytes):
        raise InvalidAudioUploadError("Malformed WebM EBML header size.")
    ebml_end = pos + ebml_size
    doc_type: str | None = None
    while pos < ebml_end:
        cid, pos = _read_ebml_vint_id(raw_bytes, pos)
        csize, pos = _read_ebml_vint_size(raw_bytes, pos)
        if csize is None or pos + csize > ebml_end:
            raise InvalidAudioUploadError("Malformed WebM EBML header element.")
        if cid == 0x4282:
            doc_type = raw_bytes[pos : pos + csize].rstrip(b"\x00").decode("ascii", "ignore").lower()
        pos += csize

    if doc_type is not None and doc_type not in ("webm", "matroska"):
        raise InvalidAudioUploadError(f"Unsupported EBML DocType {doc_type!r}; expected webm or matroska.")

    if pos >= len(raw_bytes):
        raise InvalidAudioUploadError("WebM file missing audio Segment.")
    seg_id, pos = _read_ebml_vint_id(raw_bytes, pos)
    if seg_id != 0x18538067:
        raise InvalidAudioUploadError("WebM file missing top-level Segment element.")
    seg_size, pos = _read_ebml_vint_size(raw_bytes, pos)
    seg_end = len(raw_bytes) if seg_size is None else min(len(raw_bytes), pos + seg_size)

    timecode_scale_ns = 1_000_000
    info_duration_units: float | None = None
    max_cluster_ts: int | None = None
    saw_info_or_tracks = False
    saw_cluster = False

    while pos < seg_end:
        eid, next_pos = _read_ebml_vint_id(raw_bytes, pos)
        esize, data_pos = _read_ebml_vint_size(raw_bytes, next_pos)
        elem_end = seg_end if esize is None else min(seg_end, data_pos + esize)

        if eid == 0x1549A966:  # Info
            saw_info_or_tracks = True
            p = data_pos
            while p < elem_end:
                iid, p = _read_ebml_vint_id(raw_bytes, p)
                isize, p = _read_ebml_vint_size(raw_bytes, p)
                if isize is None or p + isize > elem_end:
                    break
                val_bytes = raw_bytes[p : p + isize]
                if iid == 0x2AD7B1 and 1 <= isize <= 8:
                    scale = int.from_bytes(val_bytes, "big")
                    if scale > 0:
                        timecode_scale_ns = scale
                elif iid == 0x4489:
                    if isize == 4:
                        info_duration_units = struct.unpack(">f", val_bytes)[0]
                    elif isize == 8:
                        info_duration_units = struct.unpack(">d", val_bytes)[0]
                p += isize
        elif eid == 0x1654AE6B:  # Tracks
            saw_info_or_tracks = True
        elif eid == 0x1F43B675:  # Cluster
            saw_cluster = True
            # Read first child elements inside Cluster to capture Timestamp (0xE7) safely.
            p = data_pos
            scanned = 0
            while p < elem_end and scanned < 8:
                try:
                    cid, p2 = _read_ebml_vint_id(raw_bytes, p)
                    csize, p3 = _read_ebml_vint_size(raw_bytes, p2)
                except InvalidAudioUploadError:
                    break
                if csize is None or p3 + csize > elem_end:
                    break
                if cid == 0xE7 and 1 <= csize <= 8:
                    ts = int.from_bytes(raw_bytes[p3 : p3 + csize], "big")
                    max_cluster_ts = ts if max_cluster_ts is None else max(max_cluster_ts, ts)
                    break
                p = p3 + csize
                scanned += 1
            if esize is None:
                # Unknown-size Cluster spans until next sibling element or EOF; stop outer scan cleanly.
                break

        if esize is None and eid != 0x1F43B675:
            break
        pos = elem_end

    if not (saw_info_or_tracks or saw_cluster):
        raise InvalidAudioUploadError("Corrupt WebM file: missing Info, Tracks, and Cluster data.")

    duration_sec: float | None = None
    if info_duration_units is not None:
        if not math.isfinite(info_duration_units) or info_duration_units < 0:
            raise InvalidAudioUploadError("Invalid WebM duration metadata.")
        duration_sec = (info_duration_units * timecode_scale_ns) / 1_000_000_000.0
    elif max_cluster_ts is not None and max_cluster_ts > 0:
        duration_sec = (max_cluster_ts * timecode_scale_ns) / 1_000_000_000.0

    return duration_sec, None, None


def _parse_ogg_metadata(raw_bytes: bytes) -> tuple[float, int, int | None]:
    pos = 0
    total_len = len(raw_bytes)
    sample_rate: int | None = None
    pre_skip = 0
    channels: int | None = None
    last_granule = -1
    page_count = 0

    while pos + 27 <= total_len:
        if raw_bytes[pos : pos + 4] != b"OggS":
            raise InvalidAudioUploadError("Corrupt OGG audio page header.")
        granule = struct.unpack("<q", raw_bytes[pos + 6 : pos + 14])[0]
        num_segments = raw_bytes[pos + 26]
        seg_table_end = pos + 27 + num_segments
        if seg_table_end > total_len:
            raise InvalidAudioUploadError("Truncated OGG segment table.")
        body_len = sum(raw_bytes[pos + 27 : seg_table_end])
        body_end = seg_table_end + body_len
        if body_end > total_len:
            raise InvalidAudioUploadError("Truncated OGG page body.")
        body = raw_bytes[seg_table_end:body_end]

        if page_count == 0:
            if body.startswith(b"OpusHead") and len(body) >= 19:
                channels = body[9]
                pre_skip = struct.unpack("<H", body[10:12])[0]
                sample_rate = 48000
            elif body.startswith(b"\x01vorbis") and len(body) >= 16:
                channels = body[11]
                sample_rate = struct.unpack("<I", body[12:16])[0]

        if granule > 0:
            last_granule = max(last_granule, granule)
        page_count += 1
        pos = body_end

    if page_count == 0 or sample_rate is None or sample_rate <= 0:
        raise InvalidAudioUploadError(
            "Unsupported or corrupt OGG stream; expected Opus or Vorbis audio."
        )
    if last_granule <= 0:
        raise InvalidAudioUploadError("OGG audio contains zero duration samples.")
    effective_samples = max(0, last_granule - pre_skip)
    if effective_samples == 0:
        raise InvalidAudioUploadError("OGG audio contains zero playable duration after pre-skip.")
    return effective_samples / float(sample_rate), sample_rate, channels


def _parse_flac_metadata(raw_bytes: bytes) -> tuple[float, int, int]:
    if len(raw_bytes) < 42 or raw_bytes[:4] != b"fLaC":
        raise InvalidAudioUploadError("Truncated or invalid FLAC header.")
    block_header = raw_bytes[4]
    block_type = block_header & 0x7F
    block_len = int.from_bytes(raw_bytes[5:8], "big")
    if block_type != 0 or block_len < 34 or len(raw_bytes) < 8 + block_len:
        raise InvalidAudioUploadError("Missing FLAC STREAMINFO metadata block.")
    streaminfo = raw_bytes[8 : 8 + 34]
    # Bytes 10..17 contain: 20-bit sample_rate, 3-bit channels-1, 5-bit bps-1, 36-bit total_samples.
    packed = int.from_bytes(streaminfo[10:18], "big")
    sample_rate = (packed >> 44) & 0xFFFFF
    channels = ((packed >> 41) & 0x07) + 1
    total_samples = packed & 0xFFFFFFFFF
    if sample_rate <= 0 or total_samples <= 0:
        raise InvalidAudioUploadError("FLAC audio has zero duration or invalid sample rate.")
    return total_samples / float(sample_rate), sample_rate, channels


def _parse_mp3_metadata(raw_bytes: bytes) -> tuple[float, int, int]:
    pos = 0
    total_len = len(raw_bytes)
    if raw_bytes.startswith(b"ID3"):
        if total_len < 10:
            raise InvalidAudioUploadError("Truncated MP3 ID3v2 header.")
        tag_size = (
            ((raw_bytes[6] & 0x7F) << 21)
            | ((raw_bytes[7] & 0x7F) << 14)
            | ((raw_bytes[8] & 0x7F) << 7)
            | (raw_bytes[9] & 0x7F)
        )
        pos = 10 + tag_size
        if pos >= total_len:
            raise InvalidAudioUploadError("MP3 contains ID3 tag but no audio frames.")

    # Locate first valid MPEG audio frame header within initial 4 KB after ID3.
    search_limit = min(total_len - 4, pos + 4096)
    first_frame_pos: int | None = None
    for idx in range(pos, max(pos, search_limit + 1)):
        if _is_mpeg_sync_header(raw_bytes, idx):
            first_frame_pos = idx
            break
    if first_frame_pos is None:
        raise InvalidAudioUploadError("No valid MPEG audio frames found in MP3 file.")

    pos = first_frame_pos
    total_duration = 0.0
    frame_count = 0
    detected_sr: int | None = None
    detected_ch: int | None = None

    while pos + 4 <= total_len:
        if not _is_mpeg_sync_header(raw_bytes, pos):
            break
        b1 = raw_bytes[pos + 1]
        b2 = raw_bytes[pos + 2]
        b3 = raw_bytes[pos + 3]

        ver = (b1 >> 3) & 0x03
        layer = (b1 >> 1) & 0x03  # 3=L1, 2=L2, 1=L3
        br_idx = (b2 >> 4) & 0x0F
        sr_idx = (b2 >> 2) & 0x03
        padding = (b2 >> 1) & 0x01
        ch_mode = (b3 >> 6) & 0x03

        sample_rate = _MPEG_SAMPLE_RATES[ver][sr_idx]
        if ver == 3:  # MPEG 1
            if layer == 3:
                bitrate_kbps = _MPEG_BITRATES_V1_L1[br_idx]
                samples_per_frame = 384
                frame_len = (12 * bitrate_kbps * 1000 // sample_rate + padding) * 4
            elif layer == 2:
                bitrate_kbps = _MPEG_BITRATES_V1_L2[br_idx]
                samples_per_frame = 1152
                frame_len = 144 * bitrate_kbps * 1000 // sample_rate + padding
            else:  # Layer III
                bitrate_kbps = _MPEG_BITRATES_V1_L3[br_idx]
                samples_per_frame = 1152
                frame_len = 144 * bitrate_kbps * 1000 // sample_rate + padding
        else:  # MPEG 2 / 2.5
            if layer == 3:
                bitrate_kbps = _MPEG_BITRATES_V2_L1[br_idx]
                samples_per_frame = 384
                frame_len = (12 * bitrate_kbps * 1000 // sample_rate + padding) * 4
            elif layer == 2:
                bitrate_kbps = _MPEG_BITRATES_V2_L23[br_idx]
                samples_per_frame = 1152
                frame_len = 144 * bitrate_kbps * 1000 // sample_rate + padding
            else:  # Layer III
                bitrate_kbps = _MPEG_BITRATES_V2_L23[br_idx]
                samples_per_frame = 576
                frame_len = 72 * bitrate_kbps * 1000 // sample_rate + padding

        if frame_len <= 4 or pos + frame_len > total_len:
            break

        detected_sr = sample_rate
        detected_ch = 1 if ch_mode == 3 else 2
        total_duration += samples_per_frame / float(sample_rate)
        frame_count += 1
        pos += frame_len

    if frame_count == 0 or detected_sr is None or detected_ch is None or total_duration <= 0:
        raise InvalidAudioUploadError("Corrupt or unreadable MP3 audio stream.")
    if total_len > 2048 and frame_count < 2:
        raise InvalidAudioUploadError("Invalid MP3 stream: insufficient consecutive MPEG frames.")
    return total_duration, detected_sr, detected_ch


def validate_and_normalize_audio(
    raw_bytes: bytes,
    *,
    declared_content_type: str | None = None,
    declared_filename: str | None = None,
    max_bytes: int = 10 * 1024 * 1024,
    max_duration_seconds: float = 30.0,
) -> ValidatedAudio:
    """Validate untrusted audio bytes, enforce duration bounds, and normalize container metadata."""
    if not raw_bytes:
        raise InvalidAudioUploadError("Uploaded audio file is empty.")
    if len(raw_bytes) > max_bytes:
        raise AudioPayloadTooLargeError(
            f"Audio upload exceeds maximum allowed size of {max_bytes} bytes."
        )

    if declared_content_type:
        base_ct = declared_content_type.split(";", 1)[0].strip().lower()
        if base_ct and base_ct not in _ALLOWED_DECLARED_AUDIO_TYPES:
            raise InvalidAudioUploadError(
                f"Unsupported audio Content-Type {base_ct!r}; upload WAV, MP4/M4A/3GP, WebM, OGG, FLAC, or MP3."
            )

    container = sniff_audio_container(raw_bytes)

    if container == "wav":
        duration_sec, sample_rate, channels = _parse_wav_metadata(raw_bytes)
    elif container == "mp4":
        duration_sec, sample_rate, channels = _parse_mp4_metadata(raw_bytes)
    elif container == "webm":
        duration_sec, sample_rate, channels = _parse_webm_metadata(raw_bytes)
    elif container == "ogg":
        duration_sec, sample_rate, channels = _parse_ogg_metadata(raw_bytes)
    elif container == "flac":
        duration_sec, sample_rate, channels = _parse_flac_metadata(raw_bytes)
    else:
        duration_sec, sample_rate, channels = _parse_mp3_metadata(raw_bytes)

    if duration_sec is not None:
        if duration_sec <= 0.0:
            raise InvalidAudioUploadError("Uploaded audio recording has zero duration.")
        if duration_sec > max_duration_seconds:
            raise InvalidAudioUploadError(
                f"Audio duration ({duration_sec:.2f}s) exceeds maximum allowed {max_duration_seconds:.0f}s."
            )

    canonical_filename, canonical_mime, sarvam_codec = _CONTAINER_SPECS[container]
    base_ct = (
        declared_content_type.split(";", 1)[0].strip().lower()
        if declared_content_type
        else None
    )
    ext = (
        declared_filename.rsplit(".", 1)[-1].strip().lower()
        if declared_filename and "." in declared_filename
        else None
    )
    canonical_ext = canonical_filename.rsplit(".", 1)[-1]
    container_mismatch_corrected = bool(
        (base_ct and base_ct not in (canonical_mime, "application/octet-stream"))
        or (ext and ext != canonical_ext and not (container == "mp4" and ext in ("mp4", "m4a", "3gp", "3gpp")))
    )

    return ValidatedAudio(
        detected_container=container,
        canonical_filename=canonical_filename,
        canonical_mime_type=canonical_mime,
        sarvam_codec=sarvam_codec,
        byte_length=len(raw_bytes),
        duration_seconds=round(duration_sec, 3) if duration_sec is not None else None,
        sample_rate_hz=sample_rate,
        channels=channels,
        declared_mime_type=base_ct or None,
        container_mismatch_corrected=container_mismatch_corrected,
        raw_bytes=raw_bytes,
    )
