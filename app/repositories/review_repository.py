"""Repository for spaced-repetition ReviewRecord persistence."""

from datetime import date, datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.constants import DEFAULT_SM2_EASE_FACTOR
from app.models.poem import Poem
from app.models.review import ReviewRecord
from app.models.review_state import ReviewState


class ReviewRepository:
    """Data access helpers for user-isolated review_record queries and updates."""

    def get_pending_for_user_and_poem(
        self, db: Session, user_id: int, poem_id: int
    ) -> ReviewRecord | None:
        """Return the earliest PENDING review task for a user and poem."""
        stmt = (
            select(ReviewRecord)
            .where(
                ReviewRecord.user_id == user_id,
                ReviewRecord.poem_id == poem_id,
                ReviewRecord.review_status == "PENDING",
            )
            .order_by(ReviewRecord.review_date.asc(), ReviewRecord.id.asc())
            .limit(1)
        )
        return db.scalar(stmt)

    def list_pending_by_user(
        self,
        db: Session,
        user_id: int,
        *,
        due_on_or_before: date | None = None,
    ) -> list[tuple[ReviewRecord, Poem]]:
        """List PENDING reviews with joined Poem metadata ordered by review_date."""
        filters = [
            ReviewRecord.user_id == user_id,
            ReviewRecord.review_status == "PENDING",
        ]
        if due_on_or_before is not None:
            filters.append(ReviewRecord.review_date <= due_on_or_before)

        stmt = (
            select(ReviewRecord, Poem)
            .join(Poem, Poem.id == ReviewRecord.poem_id)
            .where(*filters)
            .order_by(ReviewRecord.review_date.asc(), ReviewRecord.id.asc())
        )
        return [(rec, poem) for rec, poem in db.execute(stmt).all()]

    def count_completed_for_poem(self, db: Session, user_id: int, poem_id: int) -> int:
        """Count completed reviews for (user_id, poem_id) to pick the next interval step."""
        stmt = (
            select(func.count())
            .select_from(ReviewRecord)
            .where(
                ReviewRecord.user_id == user_id,
                ReviewRecord.poem_id == poem_id,
                ReviewRecord.review_status == "COMPLETED",
            )
        )
        return int(db.execute(stmt).scalar_one())

    def create(
        self,
        db: Session,
        *,
        user_id: int,
        poem_id: int,
        review_date: date,
    ) -> ReviewRecord:
        """Create a PENDING review record."""
        record = ReviewRecord(
            user_id=user_id,
            poem_id=poem_id,
            review_date=review_date,
            review_status="PENDING",
        )
        db.add(record)
        db.flush()
        return record

    def complete(
        self,
        db: Session,
        record: ReviewRecord,
        *,
        score: int,
        review_result: str,
        completed_at: datetime,
    ) -> ReviewRecord:
        """Mark a PENDING review record as COMPLETED."""
        record.review_status = "COMPLETED"
        record.score = score
        record.review_result = review_result
        record.completed_at = completed_at
        db.flush()
        return record

    def get_or_create_state(
        self, db: Session, user_id: int, poem_id: int
    ) -> ReviewState:
        """Fetch or create per-user per-poem SM-2 ReviewState."""
        stmt = select(ReviewState).where(
            ReviewState.user_id == user_id,
            ReviewState.poem_id == poem_id,
        )
        state = db.scalar(stmt)
        if state is not None:
            return state
        state = ReviewState(
            user_id=user_id,
            poem_id=poem_id,
            ease_factor=DEFAULT_SM2_EASE_FACTOR,
            repetitions=0,
            interval_days=0,
            last_score=None,
        )
        db.add(state)
        db.flush()
        return state

    def list_states_by_user(
        self, db: Session, user_id: int
    ) -> dict[int, ReviewState]:
        """Return mapping of poem_id -> ReviewState for one user."""
        stmt = select(ReviewState).where(ReviewState.user_id == user_id)
        rows = list(db.scalars(stmt).all())
        return {row.poem_id: row for row in rows}
