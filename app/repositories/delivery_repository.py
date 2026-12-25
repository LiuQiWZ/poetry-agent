"""Repository for idempotent daily DeliveryRecord tracking."""

from datetime import date

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.delivery import DeliveryRecord


class DeliveryRepository:
    """Data access helpers for the delivery_record table."""

    def get_by_user_and_date(
        self, db: Session, user_id: int, scheduled_date: date
    ) -> DeliveryRecord | None:
        """Fetch the daily delivery record for a user on a specific local date."""
        stmt = select(DeliveryRecord).where(
            DeliveryRecord.user_id == user_id,
            DeliveryRecord.scheduled_date == scheduled_date,
        )
        return db.scalar(stmt)

    def create_pending_or_get(
        self,
        db: Session,
        *,
        user_id: int,
        poem_id: int,
        scheduled_date: date,
    ) -> tuple[DeliveryRecord, bool]:
        """Atomically create a PENDING delivery record or return existing one."""
        existing = self.get_by_user_and_date(db, user_id, scheduled_date)
        if existing is not None:
            return existing, False

        record = DeliveryRecord(
            user_id=user_id,
            poem_id=poem_id,
            scheduled_date=scheduled_date,
            status="PENDING",
            retry_count=0,
        )
        db.add(record)
        try:
            db.flush()
            return record, True
        except IntegrityError:
            db.rollback()
            existing = self.get_by_user_and_date(db, user_id, scheduled_date)
            if existing is None:
                raise
            return existing, False

    def list_recent(
        self,
        db: Session,
        *,
        limit: int = 50,
        user_id: int | None = None,
        status: str | None = None,
    ) -> list[DeliveryRecord]:
        """List recent delivery records ordered newest first."""
        filters = []
        if user_id is not None:
            filters.append(DeliveryRecord.user_id == user_id)
        if status is not None:
            filters.append(DeliveryRecord.status == status)

        stmt = (
            select(DeliveryRecord)
            .where(*filters)
            .order_by(DeliveryRecord.scheduled_date.desc(), DeliveryRecord.id.desc())
            .limit(limit)
        )
        return list(db.scalars(stmt).all())

    def list_recoverable_for_date(
        self,
        db: Session,
        *,
        scheduled_date: date,
        max_retries: int,
    ) -> list[DeliveryRecord]:
        """Find PENDING or retryable FAILED records for a given scheduled_date."""
        stmt = (
            select(DeliveryRecord)
            .where(
                DeliveryRecord.scheduled_date == scheduled_date,
                DeliveryRecord.status.in_(("PENDING", "FAILED")),
                DeliveryRecord.retry_count < max_retries,
            )
            .order_by(DeliveryRecord.id.asc())
        )
        return list(db.scalars(stmt).all())
