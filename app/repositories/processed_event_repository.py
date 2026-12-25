"""Repository for Feishu event_id deduplication."""

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database.base import utc_now
from app.models.processed_event import ProcessedEvent


class ProcessedEventRepository:
    """Atomic deduplication helpers backed by processed_event.event_id unique index."""

    def try_acquire(self, db: Session, event_id: str) -> bool:
        """Atomically claim an event_id for processing; return False if already handled/active."""
        event = ProcessedEvent(event_id=event_id, status="PROCESSING")
        db.add(event)
        try:
            db.commit()
            return True
        except IntegrityError:
            db.rollback()

        existing = db.scalar(
            select(ProcessedEvent).where(ProcessedEvent.event_id == event_id)
        )
        if existing is None:
            return False

        # Allow re-processing only if a previous attempt explicitly failed.
        if existing.status == "FAILED":
            existing.status = "PROCESSING"
            existing.error_message = None
            existing.processed_at = utc_now()
            db.commit()
            return True

        return False

    def mark_success(self, db: Session, event_id: str) -> None:
        """Mark a claimed event as successfully processed."""
        existing = db.scalar(
            select(ProcessedEvent).where(ProcessedEvent.event_id == event_id)
        )
        if existing is not None:
            existing.status = "SUCCESS"
            existing.error_message = None
            existing.processed_at = utc_now()
            db.commit()

    def mark_failed(self, db: Session, event_id: str, error_message: str) -> None:
        """Mark a claimed event as failed with sanitized error details."""
        existing = db.scalar(
            select(ProcessedEvent).where(ProcessedEvent.event_id == event_id)
        )
        if existing is not None:
            existing.status = "FAILED"
            existing.error_message = error_message[:1000]
            existing.processed_at = utc_now()
            db.commit()
