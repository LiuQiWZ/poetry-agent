"""ReviewRecord ORM model tracking scheduled spaced repetition reviews."""

from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class ReviewRecord(Base):
    """Tracks planned and completed spaced-repetition review tasks."""

    __tablename__ = "review_record"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    poem_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("poem.id", ondelete="CASCADE"), nullable=False, index=True
    )
    review_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    review_status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="PENDING", index=True
    )
    score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    review_result: Mapped[str | None] = mapped_column(Text, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
