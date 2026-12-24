"""HMAC-SHA256 signed, expiring session tokens (BR05, BR11).

Tokens bind `workspace_id`, `role`, `mode`, `iat`, `exp`, and `jti` using
compact base64url JSON segments signed with HMAC-SHA256 and verified in
constant time. Algorithm confusion (`alg: none`, etc.) is rejected.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
import hashlib
import hmac
import json
import re
import time
import uuid

from app.db.models import WorkspaceMode

_ALLOWED_HEADER = {"alg": "HS256", "typ": "JWT"}
_VALID_MODES = {m.value for m in WorkspaceMode}
_MAX_FUTURE_IAT_SKEW_SECONDS = 30
_STRICT_B64URL_RE = re.compile(r"^[A-Za-z0-9_-]+$")


class SessionRole(StrEnum):
    FARMER = "farmer"
    BUYER = "buyer"


_VALID_ROLES = {r.value for r in SessionRole}


class TokenError(Exception):
    """Base error for session token validation failures."""


class TokenInvalidError(TokenError):
    """Raised when a token is malformed, tampered, or fails claim validation."""


class TokenExpiredError(TokenError):
    """Raised when a token's expiration timestamp has passed."""


@dataclass(frozen=True, slots=True)
class SessionContext:
    """Verified server-side session identity extracted from a signed token."""

    workspace_id: uuid.UUID
    role: SessionRole
    mode: WorkspaceMode
    issued_at: datetime
    expires_at: datetime
    token_id: str


def _b64url_encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(segment: str) -> bytes:
    if not segment or not _STRICT_B64URL_RE.fullmatch(segment):
        raise TokenInvalidError("Invalid base64url segment")
    if len(segment) % 4 == 1:
        raise TokenInvalidError("Invalid base64url length")
    padding = "=" * (-len(segment) % 4)
    try:
        decoded = base64.urlsafe_b64decode(segment + padding)
    except Exception as exc:
        raise TokenInvalidError("Malformed base64url encoding") from exc
    if _b64url_encode(decoded) != segment:
        raise TokenInvalidError("Non-canonical base64url encoding")
    return decoded


def _sign(signing_input: bytes, secret_key: bytes) -> bytes:
    return hmac.new(secret_key, signing_input, hashlib.sha256).digest()


def create_session_token(
    *,
    workspace_id: uuid.UUID,
    role: SessionRole,
    mode: WorkspaceMode,
    secret_key: bytes,
    ttl_seconds: int,
    now_ts: int | None = None,
) -> tuple[str, SessionContext]:
    """Mint an HMAC-SHA256 signed, expiring session token."""
    if not secret_key:
        raise ValueError("Signing secret key must not be empty")
    if ttl_seconds <= 0:
        raise ValueError("ttl_seconds must be positive")
    if not isinstance(role, SessionRole):
        raise ValueError(f"Unsupported session role: {role!r}")
    if not isinstance(mode, WorkspaceMode):
        raise ValueError(f"Unsupported workspace mode: {mode!r}")

    iat = int(time.time()) if now_ts is None else int(now_ts)
    exp = iat + int(ttl_seconds)
    jti = uuid.uuid4().hex

    header_bytes = json.dumps(
        _ALLOWED_HEADER, separators=(",", ":"), sort_keys=True
    ).encode("utf-8")
    payload_bytes = json.dumps(
        {
            "workspace_id": str(workspace_id),
            "role": role.value,
            "mode": mode.value,
            "iat": iat,
            "exp": exp,
            "jti": jti,
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode("utf-8")

    header_b64 = _b64url_encode(header_bytes)
    payload_b64 = _b64url_encode(payload_bytes)
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    sig_b64 = _b64url_encode(_sign(signing_input, secret_key))

    token = f"{header_b64}.{payload_b64}.{sig_b64}"
    context = SessionContext(
        workspace_id=workspace_id,
        role=role,
        mode=mode,
        issued_at=datetime.fromtimestamp(iat, tz=timezone.utc),
        expires_at=datetime.fromtimestamp(exp, tz=timezone.utc),
        token_id=jti,
    )
    return token, context


def verify_session_token(
    token: str,
    *,
    secret_key: bytes,
    now_ts: int | None = None,
) -> SessionContext:
    """Verify an HMAC-SHA256 signed session token and return its `SessionContext`."""
    if not isinstance(token, str) or not token:
        raise TokenInvalidError("Missing session token")

    parts = token.split(".")
    if len(parts) != 3:
        raise TokenInvalidError("Malformed token structure")

    header_b64, payload_b64, sig_b64 = parts

    # Parse and strictly validate header before signature check to prevent alg confusion.
    try:
        header = json.loads(_b64url_decode(header_b64).decode("utf-8"))
    except TokenError:
        raise
    except Exception as exc:
        raise TokenInvalidError("Invalid token header JSON") from exc

    if not isinstance(header, dict) or header != _ALLOWED_HEADER:
        raise TokenInvalidError("Unsupported token algorithm or header")

    # Constant-time canonical base64url HMAC-SHA256 signature verification.
    if not _STRICT_B64URL_RE.fullmatch(sig_b64):
        raise TokenInvalidError("Invalid token signature encoding")
    signing_input = f"{header_b64}.{payload_b64}".encode("ascii")
    expected_sig_b64 = _b64url_encode(_sign(signing_input, secret_key))
    if not hmac.compare_digest(expected_sig_b64, sig_b64):
        raise TokenInvalidError("Invalid token signature")

    # Parse and validate claims.
    try:
        payload = json.loads(_b64url_decode(payload_b64).decode("utf-8"))
    except TokenError:
        raise
    except Exception as exc:
        raise TokenInvalidError("Invalid token payload JSON") from exc

    if not isinstance(payload, dict):
        raise TokenInvalidError("Token payload must be a JSON object")

    raw_workspace_id = payload.get("workspace_id")
    raw_role = payload.get("role")
    raw_mode = payload.get("mode")
    raw_iat = payload.get("iat")
    raw_exp = payload.get("exp")
    raw_jti = payload.get("jti")

    if (
        not isinstance(raw_workspace_id, str)
        or raw_role not in _VALID_ROLES
        or raw_mode not in _VALID_MODES
        or not isinstance(raw_iat, int)
        or isinstance(raw_iat, bool)
        or not isinstance(raw_exp, int)
        or isinstance(raw_exp, bool)
        or not isinstance(raw_jti, str)
        or not raw_jti
    ):
        raise TokenInvalidError("Missing or invalid session claims")

    try:
        workspace_id = uuid.UUID(raw_workspace_id)
    except ValueError as exc:
        raise TokenInvalidError("Invalid workspace_id claim") from exc

    now = int(time.time()) if now_ts is None else int(now_ts)
    if raw_exp <= raw_iat:
        raise TokenInvalidError("Invalid token lifetime")
    if raw_iat > now + _MAX_FUTURE_IAT_SKEW_SECONDS:
        raise TokenInvalidError("Token issued in the future")
    if raw_exp <= now:
        raise TokenExpiredError("Session token has expired")

    return SessionContext(
        workspace_id=workspace_id,
        role=SessionRole(raw_role),
        mode=WorkspaceMode(raw_mode),
        issued_at=datetime.fromtimestamp(raw_iat, tz=timezone.utc),
        expires_at=datetime.fromtimestamp(raw_exp, tz=timezone.utc),
        token_id=raw_jti,
    )
