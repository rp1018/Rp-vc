"""Authentication and authorization dependencies."""

from __future__ import annotations

import hmac
from typing import Annotated

from fastapi import Depends, Header, HTTPException, Request, status

from backend.config import Settings


def get_settings(request: Request) -> Settings:
    """Retrieve validated Settings from FastAPI app state."""
    return request.app.state.settings


def require_auth(
    settings: Annotated[Settings, Depends(get_settings)],
    authorization: str | None = Header(default=None),
    x_user_id: str | None = Header(default=None),
) -> str:
    """Authenticate Bearer token and enforce single-owner access.

    Returns the authorized owner user_id. Never logs tokens or secrets.
    """
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or invalid Authorization header",
            headers={"WWW-Authenticate": "Bearer"},
        )

    presented = authorization[len("Bearer ") :].strip()
    if not presented or not hmac.compare_digest(presented, settings.api_auth_token):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid authentication credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )

    if x_user_id is not None and x_user_id != settings.allowed_user_id:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="User is not authorized to access this backend",
        )

    return settings.allowed_user_id
