"""Repository for idempotent WeeklyReportRecord tracking."""

from datetime import date

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.weekly_report import WeeklyReportRecord


class WeeklyReportRepository:
    """Data access helpers for the weekly_report_record table."""

    def get_by_user_and_week(
        self, db: Session, user_id: int, week_start_date: date
    ) -> WeeklyReportRecord | None:
        """Fetch weekly report record for a user and week_start_date."""
        stmt = select(WeeklyReportRecord).where(
            WeeklyReportRecord.user_id == user_id,
            WeeklyReportRecord.week_start_date == week_start_date,
        )
        return db.scalar(stmt)

    def create_pending_or_get(
        self,
        db: Session,
        *,
        user_id: int,
        week_start_date: date,
        week_end_date: date,
    ) -> tuple[WeeklyReportRecord, bool]:
        """Atomically create a PENDING weekly report record or return existing one."""
        existing = self.get_by_user_and_week(db, user_id, week_start_date)
        if existing is not None:
            return existing, False

        record = WeeklyReportRecord(
            user_id=user_id,
            week_start_date=week_start_date,
            week_end_date=week_end_date,
            status="PENDING",
            retry_count=0,
        )
        db.add(record)
        try:
            db.flush()
            return record, True
        except IntegrityError:
            db.rollback()
            existing = self.get_by_user_and_week(db, user_id, week_start_date)
            if existing is None:
                raise
            return existing, False
