"""Single-instance APScheduler manager with file lock and timezone-aware triggers."""

import fcntl
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import IO, Any
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.date import DateTrigger
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.logger import get_logger
from app.database.connection import SessionLocal
from app.scheduler.daily_job import (
    execute_daily_push_job,
    execute_startup_recovery_job,
)
from app.services.delivery_service import DeliveryService

logger = get_logger(__name__)


class DailyPushScheduler:
    """Manages the singleton APScheduler instance for daily poetry delivery."""

    JOB_ID_SCAN = "daily_poetry_push_scan"
    JOB_ID_RECOVERY = "daily_poetry_startup_recovery"

    def __init__(
        self,
        *,
        settings: Settings | None = None,
        session_factory: Callable[[], Session] = SessionLocal,
        delivery_service: DeliveryService | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.session_factory = session_factory
        self.delivery_service = delivery_service or DeliveryService(settings=self.settings)
        self._scheduler: BackgroundScheduler | None = None
        self._lock_fp: IO[str] | None = None
        self._lock_acquired = False

    def _acquire_instance_lock(self) -> bool:
        """Acquire non-blocking exclusive flock to prevent multi-worker duplicate scheduling."""
        lock_path = Path(self.settings.scheduler_lock_file)
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fp = lock_path.open("a+", encoding="utf-8")
        try:
            fcntl.flock(fp.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            self._lock_fp = fp
            self._lock_acquired = True
            return True
        except OSError:
            fp.close()
            self._lock_fp = None
            self._lock_acquired = False
            return False

    def _release_instance_lock(self) -> None:
        if self._lock_fp is not None:
            try:
                fcntl.flock(self._lock_fp.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            finally:
                self._lock_fp.close()
                self._lock_fp = None
        self._lock_acquired = False

    def start(self, *, run_recovery: bool = True) -> bool:
        """Start scheduler if enabled and single-instance lock is acquired."""
        if self._scheduler is not None and self._scheduler.running:
            return True

        if not self.settings.scheduler_enabled:
            logger.info("DailyPushScheduler skipped (scheduler_enabled=False)")
            return False

        if not self._acquire_instance_lock():
            logger.warning(
                "DailyPushScheduler skipped: another process holds scheduler lock (%s)",
                self.settings.scheduler_lock_file,
            )
            return False

        tz = ZoneInfo(self.settings.app_timezone)
        scheduler = BackgroundScheduler(timezone=tz)
        scheduler.add_job(
            execute_daily_push_job,
            trigger=CronTrigger(second=0, timezone=tz),
            kwargs={
                "session_factory": self.session_factory,
                "delivery_service": self.delivery_service,
            },
            id=self.JOB_ID_SCAN,
            name="Daily Tang Poetry Push Scan",
            replace_existing=True,
            max_instances=1,
            coalesce=True,
            misfire_grace_time=60,
        )

        if run_recovery:
            scheduler.add_job(
                execute_startup_recovery_job,
                trigger=DateTrigger(run_date=datetime.now(tz), timezone=tz),
                kwargs={
                    "session_factory": self.session_factory,
                    "delivery_service": self.delivery_service,
                },
                id=self.JOB_ID_RECOVERY,
                name="Startup Pending Delivery Recovery",
                replace_existing=True,
                max_instances=1,
            )

        scheduler.start()
        self._scheduler = scheduler
        logger.info(
            "DailyPushScheduler started (timezone=%s, daily_push_enabled=%s)",
            self.settings.app_timezone,
            self.settings.daily_push_enabled,
        )
        return True

    def stop(self) -> None:
        """Shut down APScheduler cleanly and release the instance lock."""
        if self._scheduler is not None:
            if self._scheduler.running:
                self._scheduler.shutdown(wait=False)
            self._scheduler = None
        self._release_instance_lock()
        logger.info("DailyPushScheduler stopped")

    def get_status(self) -> dict[str, Any]:
        """Return live scheduler state and registered jobs for admin diagnostics."""
        jobs: list[dict[str, Any]] = []
        running = bool(self._scheduler is not None and self._scheduler.running)
        if self._scheduler is not None:
            for job in self._scheduler.get_jobs():
                jobs.append(
                    {
                        "id": job.id,
                        "name": job.name,
                        "next_run_time": (
                            job.next_run_time.isoformat() if job.next_run_time else None
                        ),
                    }
                )
        return {
            "running": running,
            "lock_acquired": self._lock_acquired,
            "daily_push_enabled": self.settings.daily_push_enabled,
            "default_push_time": self.settings.daily_push_time,
            "timezone": self.settings.app_timezone,
            "jobs": jobs,
        }
