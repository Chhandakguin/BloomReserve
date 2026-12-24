"""Narrowly scoped ASGI upload guard preventing unauthenticated/oversized multipart exhaustion (P2-01).

Applies strictly to:
- `POST /api/voice/stt-extract` (expected file field: `audio`)
- `POST /api/harvests/{lot_id}/inspect` (expected file field: `image`)

Enforcement order (before FastAPI route dependency resolution or multipart parsing):
1. Authenticate signed session token & verify backing workspace + `farmer` role (`401` / `403`)
   without reading any bytes from the ASGI `receive` stream.
2. Enforce cumulative HTTP body byte cap (`max_file_bytes + multipart_overhead`) for both
   fixed-length (`Content-Length`) and chunked streaming requests (`413`).
3. For `multipart/form-data` requests, invoke Starlette's built-in `MultiPartParser` with
   strict bounds (`max_files=1`, `max_fields`, `max_part_size`) to reject unexpected extra
   files/parts (`422` / `413` / `400`) before forwarding the bounded body to FastAPI.
"""

from __future__ import annotations

from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from http.cookies import SimpleCookie
import re
from typing import Any

from fastapi import FastAPI, HTTPException, status
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from starlette.requests import cookie_parser
from starlette.routing import get_route_path
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.auth.dependencies import (
    extract_raw_token_from_values,
    verify_session_with_workspace,
)
from app.auth.tokens import SessionRole
from app.config import Settings, get_settings
from app.db.session import create_session_factory, get_db, get_engine

_MULTIPART_OVERHEAD_BYTES = 64 * 1024  # 64 KiB for boundaries, headers, and small form fields
_MAX_NON_FILE_PART_BYTES = 16 * 1024   # 16 KiB cap for non-file multipart text fields
_REPLAY_SLICE_BYTES = 64 * 1024        # Coalesced slice size for parser & FastAPI replay

_INSPECT_PATH_RE = re.compile(r"^/api/harvests/[^/]+/inspect/?$")
_VOICE_STT_PATH_RE = re.compile(r"^/api/voice/stt-extract/?$")


@dataclass(frozen=True)
class _UploadRouteRule:
    expected_file_field: str
    max_fields: int
    max_file_bytes_attr: str


_INSPECT_RULE = _UploadRouteRule(
    expected_file_field="image",
    max_fields=4,
    max_file_bytes_attr="vision_max_image_bytes",
)
_VOICE_STT_RULE = _UploadRouteRule(
    expected_file_field="audio",
    max_fields=8,
    max_file_bytes_attr="voice_max_audio_bytes",
)


def _match_upload_rule(scope: Scope) -> _UploadRouteRule | None:
    if scope.get("type") != "http" or scope.get("method", "").upper() != "POST":
        return None
    path = get_route_path(scope)
    if _VOICE_STT_PATH_RE.match(path):
        return _VOICE_STT_RULE
    if _INSPECT_PATH_RE.match(path):
        return _INSPECT_RULE
    return None


def _extract_cookie_value(headers: Headers, cookie_name: str) -> str | None:
    raw_cookie = headers.get("cookie")
    if not raw_cookie:
        return None
    parsed = cookie_parser(raw_cookie)
    if cookie_name in parsed:
        return parsed[cookie_name]
    simple = SimpleCookie()
    try:
        simple.load(raw_cookie)
    except Exception:
        return None
    morsel = simple.get(cookie_name)
    return morsel.value if morsel is not None else None


async def _send_json_error(
    scope: Scope,
    receive: Receive,
    send: Send,
    *,
    status_code: int,
    detail: str,
    headers: dict[str, str] | None = None,
) -> None:
    response = JSONResponse(
        status_code=status_code,
        content={"detail": detail},
        headers=headers,
    )
    await response(scope, receive, send)


class MultipartUploadGuardMiddleware:
    """Scoped ASGI middleware guarding `/api/voice/stt-extract` and `/api/harvests/{lot_id}/inspect`."""

    def __init__(self, app: ASGIApp, *, fastapi_app: FastAPI) -> None:
        self.app = app
        self._fastapi_app = fastapi_app

    def _get_settings(self) -> Settings:
        settings: Settings | None = getattr(self._fastapi_app.state, "settings", None)
        return settings if settings is not None else get_settings()

    def _authenticate_farmer(self, headers: Headers, settings: Settings) -> None:
        raw_token = extract_raw_token_from_values(
            headers.get("authorization"),
            _extract_cookie_value(headers, settings.session_cookie_name),
        )

        override_db = self._fastapi_app.dependency_overrides.get(get_db)
        if override_db is not None:
            db_gen = override_db()
            db = next(db_gen)
            try:
                session_ctx = verify_session_with_workspace(
                    raw_token, settings=settings, db=db
                )
            finally:
                try:
                    next(db_gen)
                except StopIteration:
                    pass
                else:
                    db_gen.close()
        else:
            db_engine = getattr(self._fastapi_app.state, "db_engine", None) or get_engine()
            session_factory = create_session_factory(db_engine)
            db = session_factory()
            try:
                session_ctx = verify_session_with_workspace(
                    raw_token, settings=settings, db=db
                )
            finally:
                db.close()

        if session_ctx.role != SessionRole.FARMER:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient role permissions for this operation",
            )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        rule = _match_upload_rule(scope)
        if rule is None:
            await self.app(scope, receive, send)
            return

        settings = self._get_settings()
        headers = Headers(scope=scope)

        # Stage 1: Authenticate & authorize farmer BEFORE reading any request body bytes.
        try:
            self._authenticate_farmer(headers, settings)
        except HTTPException as exc:
            await _send_json_error(
                scope,
                receive,
                send,
                status_code=exc.status_code,
                detail=str(exc.detail),
                headers=dict(exc.headers) if exc.headers else None,
            )
            return

        # Stage 2: Enforce cumulative body cap for fixed-length & chunked uploads.
        max_file_bytes = int(getattr(settings, rule.max_file_bytes_attr))
        max_body_bytes = max_file_bytes + _MULTIPART_OVERHEAD_BYTES

        raw_cl = headers.get("content-length")
        if raw_cl is not None:
            try:
                declared_len = int(raw_cl.strip())
            except ValueError:
                await _send_json_error(
                    scope,
                    receive,
                    send,
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid Content-Length header.",
                )
                return
            if declared_len < 0:
                await _send_json_error(
                    scope,
                    receive,
                    send,
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="Invalid negative Content-Length header.",
                )
                return
            if declared_len > max_body_bytes:
                await _send_json_error(
                    scope,
                    receive,
                    send,
                    status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                    detail=(
                        f"Upload request body exceeds maximum allowed size of "
                        f"{max_body_bytes} bytes."
                    ),
                )
                return

        body_buffer = bytearray()
        while True:
            message: Message = await receive()
            msg_type = message.get("type")
            if msg_type == "http.disconnect":
                return
            if msg_type != "http.request":
                continue
            chunk = message.get("body", b"")
            if chunk:
                if len(body_buffer) + len(chunk) > max_body_bytes:
                    await _send_json_error(
                        scope,
                        receive,
                        send,
                        status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                        detail=(
                            f"Upload request body exceeds maximum allowed size of "
                            f"{max_body_bytes} bytes."
                        ),
                    )
                    return
                body_buffer.extend(chunk)
            if not message.get("more_body", False):
                break

        # Stage 3: Bounded multipart inspection using Starlette's MultiPartParser
        # to reject unexpected extra files/fields before forwarding to FastAPI.
        content_type = headers.get("content-type", "")
        if content_type.split(";", 1)[0].strip().lower() == "multipart/form-data":

            async def _bounded_stream() -> AsyncGenerator[bytes, None]:
                total_len = len(body_buffer)
                for offset in range(0, total_len, _REPLAY_SLICE_BYTES):
                    yield bytes(body_buffer[offset : offset + _REPLAY_SLICE_BYTES])

            parser = MultiPartParser(
                headers,
                _bounded_stream(),
                max_files=1,
                max_fields=rule.max_fields,
                max_part_size=_MAX_NON_FILE_PART_BYTES,
            )
            form = None
            try:
                form = await parser.parse()
                for field_name, value in form.multi_items():
                    if isinstance(value, UploadFile):
                        if field_name != rule.expected_file_field:
                            await _send_json_error(
                                scope,
                                receive,
                                send,
                                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
                                detail=(
                                    f"Unexpected file field {field_name!r}; "
                                    f"only {rule.expected_file_field!r} is permitted."
                                ),
                            )
                            return
                        if value.size is not None and value.size > max_file_bytes:
                            await _send_json_error(
                                scope,
                                receive,
                                send,
                                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                                detail=(
                                    f"Uploaded file exceeds maximum allowed size of "
                                    f"{max_file_bytes} bytes."
                                ),
                            )
                            return
            except MultiPartException as exc:
                msg = exc.message or "Malformed multipart upload."
                lower_msg = msg.lower()
                if "too many files" in lower_msg or "too many fields" in lower_msg:
                    err_status = status.HTTP_422_UNPROCESSABLE_CONTENT
                elif "exceeded maximum size" in lower_msg:
                    err_status = status.HTTP_413_CONTENT_TOO_LARGE
                else:
                    err_status = status.HTTP_400_BAD_REQUEST
                await _send_json_error(
                    scope,
                    receive,
                    send,
                    status_code=err_status,
                    detail=msg,
                )
                return
            finally:
                if form is not None:
                    await form.close()

        # Stage 4: Forward the bounded buffer to FastAPI in coalesced slices without rewriting its parser.
        replay_offset = 0
        total_len = len(body_buffer)
        body_sent = False

        async def _replay_receive() -> Message:
            nonlocal replay_offset, body_sent
            if not body_sent:
                if total_len == 0:
                    body_sent = True
                    return {"type": "http.request", "body": b"", "more_body": False}
                next_offset = min(replay_offset + _REPLAY_SLICE_BYTES, total_len)
                slice_bytes = bytes(body_buffer[replay_offset:next_offset])
                replay_offset = next_offset
                more = replay_offset < total_len
                if not more:
                    body_sent = True
                return {"type": "http.request", "body": slice_bytes, "more_body": more}
            return await receive()

        await self.app(scope, _replay_receive, send)
