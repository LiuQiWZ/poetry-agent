"""Executable job functions invoked by APScheduler."""

from collections.abc import Callable

from sqlalchemy.orm import Session

from app.core.logger import get_logger
from app.database.connection import SessionLocal
from app.services.delivery_service import DeliveryBatchSummary, DeliveryService

logger = get_logger(__name__)


def execute_daily_push_job(
    *,
    session_factory: Callable[[], Session] = SessionLocal,
    delivery_service: DeliveryService | None = None,
) -> DeliveryBatchSummary:
    """Run one scheduled scan across push-enabled users."""
    service = delivery_service or DeliveryService()
    with session_factory() as db:
        summary = service.run_scheduled_scan(db)
    if summary.sent or summary.failed or summary.uncertain:
        logger.info(
            "Daily push scan summary: checked=%d sent=%d skipped=%d failed=%d uncertain=%d",
            summary.checked_users,
            summary.sent,
            summary.skipped,
            summary.failed,
            summary.uncertain,
        )
    return summary


def execute_startup_recovery_job(
    *,
    session_factory: Callable[[], Session] = SessionLocal,
    delivery_service: DeliveryService | None = None,
) -> DeliveryBatchSummary:
    """Compensate due/pending/retryable deliveries for today after service startup."""
    service = delivery_service or DeliveryService()
    with session_factory() as db:
        summary = service.recover_pending_tasks(db)
    logger.info(
        "Startup push recovery completed: checked=%d sent=%d skipped=%d failed=%d uncertain=%d",
        summary.checked_users,
        summary.sent,
        summary.skipped,
        summary.failed,
        summary.uncertain,
    )
    return summary
