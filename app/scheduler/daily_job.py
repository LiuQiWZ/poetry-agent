"""Executable job functions invoked by APScheduler."""

from collections.abc import Callable

from sqlalchemy.orm import Session

from app.core.logger import get_logger
from app.database.connection import SessionLocal
from app.services.delivery_service import DeliveryBatchSummary, DeliveryService
from app.services.weekly_report_service import WeeklyReportService

logger = get_logger(__name__)


def execute_daily_push_job(
    *,
    session_factory: Callable[[], Session] = SessionLocal,
    delivery_service: DeliveryService | None = None,
    weekly_report_service: WeeklyReportService | None = None,
) -> DeliveryBatchSummary:
    """Run one scheduled scan across push-enabled users (daily poems + due weekly reports)."""
    service = delivery_service or DeliveryService()
    weekly_service = weekly_report_service or WeeklyReportService(
        feishu_client=service.feishu_client,
        settings=service.settings,
    )
    with session_factory() as db:
        summary = service.run_scheduled_scan(db)
        weekly_summary = weekly_service.run_scheduled_scan(db)
    if summary.sent or summary.failed or summary.uncertain:
        logger.info(
            "Daily push scan summary: checked=%d sent=%d skipped=%d failed=%d uncertain=%d",
            summary.checked_users,
            summary.sent,
            summary.skipped,
            summary.failed,
            summary.uncertain,
        )
    if weekly_summary.sent or weekly_summary.failed or weekly_summary.uncertain:
        logger.info(
            "Weekly report scan summary: checked=%d sent=%d skipped=%d failed=%d uncertain=%d",
            weekly_summary.checked_users,
            weekly_summary.sent,
            weekly_summary.skipped,
            weekly_summary.failed,
            weekly_summary.uncertain,
        )
    return summary


def execute_startup_recovery_job(
    *,
    session_factory: Callable[[], Session] = SessionLocal,
    delivery_service: DeliveryService | None = None,
    weekly_report_service: WeeklyReportService | None = None,
) -> DeliveryBatchSummary:
    """Compensate due/pending/retryable deliveries for today after service startup."""
    service = delivery_service or DeliveryService()
    weekly_service = weekly_report_service or WeeklyReportService(
        feishu_client=service.feishu_client,
        settings=service.settings,
    )
    with session_factory() as db:
        summary = service.recover_pending_tasks(db)
        weekly_summary = weekly_service.run_scheduled_scan(db)
    logger.info(
        "Startup push recovery completed: checked=%d sent=%d skipped=%d failed=%d uncertain=%d "
        "(weekly sent=%d failed=%d)",
        summary.checked_users,
        summary.sent,
        summary.skipped,
        summary.failed,
        summary.uncertain,
        weekly_summary.sent,
        weekly_summary.failed,
    )
    return summary
