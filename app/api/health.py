"""Health check endpoint."""

from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.logger import get_logger
from app.database.connection import check_database_health, get_db

router = APIRouter(tags=["health"])
logger = get_logger(__name__)


@router.get("/health", summary="Service and database health check")
def health_check(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> Any:
    """Return service metadata and database connectivity status."""
    timestamp = datetime.now(timezone.utc).isoformat()
    try:
        db_status = check_database_health(db)
        return {
            "status": "ok",
            "service": settings.app_name,
            "environment": settings.app_env,
            "timezone": settings.app_timezone,
            "timestamp": timestamp,
            "database": db_status,
        }
    except SQLAlchemyError as exc:
        logger.exception("Health check database query failed: %s", exc)
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content={
                "status": "error",
                "service": settings.app_name,
                "environment": settings.app_env,
                "timezone": settings.app_timezone,
                "timestamp": timestamp,
                "database": {"status": "error", "detail": "Database unreachable"},
            },
        )
