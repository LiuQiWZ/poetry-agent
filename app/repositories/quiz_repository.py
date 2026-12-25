"""Repository for persistent QuizSession state across restarts."""

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.quiz_session import QuizSession


class QuizRepository:
    """Data access helpers for user-isolated recitation test sessions."""

    def get_active_by_user(self, db: Session, user_id: int) -> QuizSession | None:
        """Return the current ACTIVE quiz session for a user, if any."""
        stmt = (
            select(QuizSession)
            .where(QuizSession.user_id == user_id, QuizSession.status == "ACTIVE")
            .order_by(QuizSession.id.desc())
            .limit(1)
        )
        return db.scalar(stmt)

    def cancel_active_for_user(self, db: Session, user_id: int) -> int:
        """Mark all existing ACTIVE quiz sessions for a user as CANCELLED."""
        stmt = select(QuizSession).where(
            QuizSession.user_id == user_id,
            QuizSession.status == "ACTIVE",
        )
        active_rows = list(db.scalars(stmt).all())
        for row in active_rows:
            row.status = "CANCELLED"
        if active_rows:
            db.flush()
        return len(active_rows)

    def count_by_user_and_poem(self, db: Session, user_id: int, poem_id: int) -> int:
        """Count prior quiz attempts for a user and poem (used for question rotation)."""
        stmt = (
            select(func.count())
            .select_from(QuizSession)
            .where(QuizSession.user_id == user_id, QuizSession.poem_id == poem_id)
        )
        return int(db.execute(stmt).scalar_one())

    def create(
        self,
        db: Session,
        *,
        user_id: int,
        poem_id: int,
        quiz_type: str,
        question_text: str,
        expected_answer: str,
    ) -> QuizSession:
        """Create and flush a new ACTIVE quiz session."""
        session = QuizSession(
            user_id=user_id,
            poem_id=poem_id,
            quiz_type=quiz_type,
            question_text=question_text,
            expected_answer=expected_answer,
            status="ACTIVE",
        )
        db.add(session)
        db.flush()
        return session

    def complete(
        self,
        db: Session,
        quiz: QuizSession,
        *,
        score: int,
        feedback: str,
        completed_at: datetime,
    ) -> QuizSession:
        """Mark an active quiz session as COMPLETED with score and feedback."""
        quiz.status = "COMPLETED"
        quiz.score = score
        quiz.feedback = feedback
        quiz.completed_at = completed_at
        db.flush()
        return quiz
