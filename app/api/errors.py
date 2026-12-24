"""HTTP error translation for transactional domain errors."""

from __future__ import annotations

from typing import NoReturn

from fastapi import HTTPException, status

from app.services.transactions import (
    ConflictOperationError,
    DomainOperationError,
    ForbiddenOperationError,
    NotFoundOperationError,
    ValidationOperationError,
)


def raise_http_from_domain_error(exc: DomainOperationError) -> NoReturn:
    """Translate a `DomainOperationError` into the appropriate `HTTPException`."""
    if isinstance(exc, NotFoundOperationError):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    if isinstance(exc, ForbiddenOperationError):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    if isinstance(exc, ValidationOperationError):
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
    if isinstance(exc, ConflictOperationError):
        detail: dict[str, object] = {"message": exc.message}
        if exc.proposal_status is not None:
            detail["proposal_status"] = exc.proposal_status
        if exc.reasons:
            detail["reasons"] = exc.reasons
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=detail) from exc
    raise HTTPException(
        status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
    ) from exc
