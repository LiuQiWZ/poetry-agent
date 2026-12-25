"""Shared FastAPI dependencies for user identification and admin authentication."""

import hmac

from fastapi import Depends, Header, Query
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.core.config import Settings, get_settings
from app.core.constants import DEFAULT_TEST_USER_OPEN_ID
from app.core.exceptions import UnauthorizedError

_bearer_scheme = HTTPBearer(auto_error=False)


def resolve_user_open_id(
    x_user_open_id: str | None = Header(default=None, alias="X-User-Open-Id"),
    feishu_open_id: str | None = Query(default=None),
) -> str:
    """Resolve user open_id from header or query param for user-isolated endpoints."""
    candidate = (x_user_open_id or feishu_open_id or DEFAULT_TEST_USER_OPEN_ID).strip()
    return candidate or DEFAULT_TEST_USER_OPEN_ID


def require_admin_token(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer_scheme),
    settings: Settings = Depends(get_settings),
) -> None:
    """Enforce Bearer token authentication on administrative endpoints."""
    configured = settings.admin_api_token.strip()
    if not configured:
        raise UnauthorizedError("Admin API token is not configured")

    if credentials is None or credentials.scheme.lower() != "bearer":
        raise UnauthorizedError("Missing or malformed authorization credentials")

    provided = credentials.credentials.strip()
    if not hmac.compare_digest(provided, configured):
        raise UnauthorizedError("Invalid admin token")
