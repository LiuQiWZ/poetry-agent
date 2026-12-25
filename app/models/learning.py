"""LearningRecord ORM model tracking per-user poem learning progress."""

from datetime import date, datetime

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Integer, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utc_now


class LearningRecord(Base):
    """Tracks study status, memorization flag, and mastery level for a user and poem."""

    __tablename__ = "learning_record"
    __table_args__ = (
        UniqueConstraint("user_id", "poem_id", name="uq_learning_record_user_poem"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    poem_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("poem.id", ondelete="CASCADE"), nullable=False, index=True
    )
    study_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    study_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="PUSHED", index=True
    )
    memorized: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    mastery_level: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    question_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
