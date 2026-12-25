"""Shared FastAPI dependencies for user identification and admin authentication."""

import hmac

from fastapi import Depends, Header, Query

from app.core.config import Settings, get_settings
from app.core.constants import DEFAULT_TEST_USER_OPEN_ID
from app.core.exceptions import UnauthorizedError


def resolve_user_open_id(
    x_user_open_id: str | None = Header(default=None, alias="X-User-Open-Id"),
    feishu_open_id: str | None = Query(default=None),
) -> str:
    """Resolve user open_id from header or query param for user-isolated endpoints."""
    candidate = (x_user_open_id or feishu_open_id or DEFAULT_TEST_USER_OPEN_ID).strip()
    return candidate or DEFAULT_TEST_USER_OPEN_ID


def require_admin_token(
    authorization: str | None = Header(default=None, alias="Authorization"),
    settings: Settings = Depends(get_settings),
) -> None:
    """Enforce Bearer token authentication on administrative endpoints."""
    configured = settings.admin_api_token.strip()
    if not configured:
        raise UnauthorizedError("Admin API token is not configured")

    if not authorization or not authorization.startswith("Bearer "):
        raise UnauthorizedError("Missing or malformed Bearer token")

    provided = authorization.removeprefix("Bearer ").strip()
    if not hmac.compare_digest(provided, configured):
        raise UnauthorizedError("Invalid admin token")
