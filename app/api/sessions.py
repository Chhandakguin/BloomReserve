"""Session minting, demo role switching, and workspace-scoped endpoints (BR05, BR11)."""

from __future__ import annotations

from datetime import datetime
import time
import uuid

from fastapi import APIRouter, Body, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict
from sqlalchemy.orm import Session

from app.auth.dependencies import (
    assert_workspace_access,
    get_app_settings,
    get_current_session,
)
from app.auth.tokens import SessionContext, SessionRole, create_session_token
from app.config import Settings
from app.db.models import Workspace, WorkspaceMode
from app.db.session import get_db

router = APIRouter(prefix="/api", tags=["sessions"])


class DemoSessionCreateRequest(BaseModel):
    """Request payload to mint an isolated demo workspace session."""

    model_config = ConfigDict(extra="forbid")

    role: SessionRole = SessionRole.FARMER


class RoleSwitchRequest(BaseModel):
    """Request payload to switch farmer/buyer role within the same demo workspace."""

    model_config = ConfigDict(extra="forbid")

    role: SessionRole


class SessionResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    workspace_id: uuid.UUID
    role: SessionRole
    mode: WorkspaceMode
    expires_at: datetime


class SessionInfoResponse(BaseModel):
    workspace_id: uuid.UUID
    role: SessionRole
    mode: WorkspaceMode
    expires_at: datetime


class WorkspaceResponse(BaseModel):
    id: uuid.UUID
    mode: WorkspaceMode
    created_at: datetime


def _set_session_cookie(
    response: Response,
    *,
    token: str,
    max_age: int,
    settings: Settings,
) -> None:
    response.set_cookie(
        key=settings.session_cookie_name,
        value=token,
        max_age=max_age,
        httponly=True,
        samesite="lax",
        secure=settings.app_env == "production",
        path="/",
    )


@router.post(
    "/sessions/demo",
    response_model=SessionResponse,
    status_code=status.HTTP_201_CREATED,
)
def create_demo_session(
    response: Response,
    payload: DemoSessionCreateRequest | None = Body(default=None),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> SessionResponse:
    """Create a fresh isolated demo workspace and mint a signed session token."""
    requested_role = payload.role if payload is not None else SessionRole.FARMER

    workspace = Workspace(mode=WorkspaceMode.DEMO_ISOLATED.value)
    db.add(workspace)
    db.commit()
    db.refresh(workspace)

    token, session_ctx = create_session_token(
        workspace_id=workspace.id,
        role=requested_role,
        mode=WorkspaceMode.DEMO_ISOLATED,
        secret_key=settings.get_session_signing_key(),
        ttl_seconds=settings.session_ttl_seconds,
    )
    _set_session_cookie(
        response,
        token=token,
        max_age=settings.session_ttl_seconds,
        settings=settings,
    )
    return SessionResponse(
        access_token=token,
        workspace_id=session_ctx.workspace_id,
        role=session_ctx.role,
        mode=session_ctx.mode,
        expires_at=session_ctx.expires_at,
    )


@router.post(
    "/sessions/demo/switch-role",
    response_model=SessionResponse,
    status_code=status.HTTP_200_OK,
)
def switch_demo_role(
    payload: RoleSwitchRequest,
    response: Response,
    session_ctx: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> SessionResponse:
    """Switch farmer/buyer role strictly within the same isolated demo workspace.

    - Forbidden for non-demo (`farmer_live`) workspaces.
    - Strictly bound to `session_ctx.workspace_id` from the verified signed token.
    - Preserves remaining session lifetime so role switching cannot extend expiry.
    """
    workspace = db.get(Workspace, session_ctx.workspace_id)
    if workspace is None or workspace.mode != WorkspaceMode.DEMO_ISOLATED.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Role switching is only permitted within isolated demo workspaces",
        )

    now_ts = int(time.time())
    remaining_ttl = int(session_ctx.expires_at.timestamp()) - now_ts
    if remaining_ttl <= 0:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token, new_ctx = create_session_token(
        workspace_id=session_ctx.workspace_id,
        role=payload.role,
        mode=WorkspaceMode.DEMO_ISOLATED,
        secret_key=settings.get_session_signing_key(),
        ttl_seconds=remaining_ttl,
        now_ts=now_ts,
    )
    _set_session_cookie(
        response,
        token=token,
        max_age=remaining_ttl,
        settings=settings,
    )
    return SessionResponse(
        access_token=token,
        workspace_id=new_ctx.workspace_id,
        role=new_ctx.role,
        mode=new_ctx.mode,
        expires_at=new_ctx.expires_at,
    )


@router.get(
    "/sessions/me",
    response_model=SessionInfoResponse,
    status_code=status.HTTP_200_OK,
)
def get_my_session(
    session_ctx: SessionContext = Depends(get_current_session),
) -> SessionInfoResponse:
    """Return the verified server-side session identity."""
    return SessionInfoResponse(
        workspace_id=session_ctx.workspace_id,
        role=session_ctx.role,
        mode=session_ctx.mode,
        expires_at=session_ctx.expires_at,
    )


@router.get(
    "/workspaces/{workspace_id}",
    response_model=WorkspaceResponse,
    status_code=status.HTTP_200_OK,
)
def get_workspace(
    workspace_id: uuid.UUID,
    session_ctx: SessionContext = Depends(get_current_session),
    db: Session = Depends(get_db),
) -> WorkspaceResponse:
    """Return workspace metadata strictly if it matches the authenticated session."""
    assert_workspace_access(session_ctx, workspace_id)

    workspace = db.get(Workspace, workspace_id)
    if workspace is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Workspace not found",
        )
    return WorkspaceResponse(
        id=workspace.id,
        mode=WorkspaceMode(workspace.mode),
        created_at=workspace.created_at,
    )
