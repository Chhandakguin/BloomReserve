"""FastAPI authentication and role/workspace authorization dependencies (BR05, BR11).

Raw client-supplied `X-Workspace-Id` headers are never trusted; identity is
derived exclusively from server-issued HMAC-SHA256 signed session tokens
(Bearer header or HttpOnly cookie) and cross-checked against the workspace record.
"""

from __future__ import annotations

from collections.abc import Callable
import uuid

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.auth.tokens import (
    SessionContext,
    SessionRole,
    TokenExpiredError,
    TokenInvalidError,
    verify_session_token,
)
from app.config import Settings, get_settings
from app.db.models import Workspace
from app.db.session import get_db


def get_app_settings(request: Request) -> Settings:
    """Resolve active Settings (from app.state if injected, else default settings)."""
    settings: Settings | None = getattr(request.app.state, "settings", None)
    return settings if settings is not None else get_settings()


def extract_raw_token_from_values(
    auth_header: str | None, cookie_token: str | None
) -> str:
    """Extract signed token from raw `Authorization` header or session cookie value.

    If an `Authorization` header is present, it must use the `Bearer` scheme;
    malformed headers fail closed rather than falling back to cookies.
    """
    if auth_header is not None:
        parts = auth_header.strip().split(" ", 1)
        if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Authorization header format",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return parts[1].strip()

    if cookie_token:
        return cookie_token.strip()

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication required",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _extract_raw_token(request: Request, cookie_name: str) -> str:
    """Extract signed token from `Authorization: Bearer <token>` or HttpOnly cookie."""
    return extract_raw_token_from_values(
        request.headers.get("authorization"),
        request.cookies.get(cookie_name),
    )


def verify_session_with_workspace(
    raw_token: str,
    *,
    settings: Settings,
    db: Session,
) -> SessionContext:
    """Verify HMAC-SHA256 session token and confirm its backing workspace exists."""
    try:
        session_ctx = verify_session_token(
            raw_token,
            secret_key=settings.get_session_signing_key(),
        )
    except TokenExpiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    except TokenInvalidError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid session token",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    workspace = db.get(Workspace, session_ctx.workspace_id)
    if workspace is None or workspace.mode != session_ctx.mode.value:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session workspace is invalid or no longer exists",
            headers={"WWW-Authenticate": "Bearer"},
        )

    return session_ctx


def get_current_session(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> SessionContext:
    """Verify the signed session token and confirm the backing workspace exists."""
    raw_token = _extract_raw_token(request, settings.session_cookie_name)
    return verify_session_with_workspace(raw_token, settings=settings, db=db)


def require_role(*allowed_roles: SessionRole) -> Callable[..., SessionContext]:
    """Dependency factory enforcing that the authenticated session holds an allowed role."""
    allowed = frozenset(allowed_roles)

    def _dependency(
        session_ctx: SessionContext = Depends(get_current_session),
    ) -> SessionContext:
        if session_ctx.role not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient role permissions for this operation",
            )
        return session_ctx

    return _dependency


require_farmer = require_role(SessionRole.FARMER)
require_buyer = require_role(SessionRole.BUYER)


def assert_workspace_access(
    session_ctx: SessionContext, target_workspace_id: uuid.UUID
) -> None:
    """Enforce that the authenticated session belongs to `target_workspace_id`."""
    if session_ctx.workspace_id != target_workspace_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cross-workspace access is forbidden",
        )
