"""Authentication and workspace-scoped session authorization for BloomReserve."""

from app.auth.dependencies import (
    assert_workspace_access,
    get_current_session,
    require_buyer,
    require_farmer,
    require_role,
)
from app.auth.tokens import (
    SessionContext,
    SessionRole,
    TokenError,
    TokenExpiredError,
    TokenInvalidError,
    create_session_token,
    verify_session_token,
)

__all__ = [
    "SessionContext",
    "SessionRole",
    "TokenError",
    "TokenExpiredError",
    "TokenInvalidError",
    "assert_workspace_access",
    "create_session_token",
    "get_current_session",
    "require_buyer",
    "require_farmer",
    "require_role",
    "verify_session_token",
]
