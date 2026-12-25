"""Repository for user-isolated LearningRecord persistence."""

from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.learning import LearningRecord


class LearningRepository:
    """Data access helpers for learning_record."""

    def get_by_user_and_poem(
        self, db: Session, user_id: int, poem_id: int
    ) -> LearningRecord | None:
        """Fetch learning record for a specific user and poem."""
        stmt = select(LearningRecord).where(
            LearningRecord.user_id == user_id,
            LearningRecord.poem_id == poem_id,
        )
        return db.scalar(stmt)

    def create_or_get(
        self,
        db: Session,
        *,
        user_id: int,
        poem_id: int,
        study_date: date,
        study_status: str = "PUSHED",
    ) -> tuple[LearningRecord, bool]:
        """Get existing record for (user_id, poem_id) or create a new one."""
        existing = self.get_by_user_and_poem(db, user_id, poem_id)
        if existing is not None:
            return existing, False

        record = LearningRecord(
            user_id=user_id,
            poem_id=poem_id,
            study_date=study_date,
            study_status=study_status,
            memorized=False,
            mastery_level=0,
            question_count=0,
        )
        db.add(record)
        db.flush()
        return record, True

    def list_by_user(self, db: Session, user_id: int) -> list[LearningRecord]:
        """List all learning records belonging to one user."""
        stmt = (
            select(LearningRecord)
            .where(LearningRecord.user_id == user_id)
            .order_by(LearningRecord.study_date.desc(), LearningRecord.id.desc())
        )
        return list(db.scalars(stmt).all())

    def update_status(
        self,
        db: Session,
        record: LearningRecord,
        *,
        study_status: str | None = None,
        memorized: bool | None = None,
        mastery_level: int | None = None,
        completed_at: datetime | None = None,
    ) -> LearningRecord:
        """Update learning record progress fields."""
        if study_status is not None:
            record.study_status = study_status
        if memorized is not None:
            record.memorized = memorized
        if mastery_level is not None:
            record.mastery_level = mastery_level
        if completed_at is not None:
            record.completed_at = completed_at
        db.flush()
        return record
