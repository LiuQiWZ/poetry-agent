"""UserStudyPlan ORM model storing per-user daily push quota and batch progress."""

from datetime import date, datetime

from sqlalchemy import Date, DateTime, ForeignKey, Integer
from sqlalchemy.orm import Mapped, mapped_column

from app.core.constants import DEFAULT_DAILY_PUSH_COUNT
from app.database.base import Base, utc_now


class UserStudyPlan(Base):
    """Stores customizable per-user daily push count and partial-batch resumption state."""

    __tablename__ = "user_study_plan"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("user.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
        index=True,
    )
    daily_push_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=DEFAULT_DAILY_PUSH_COUNT
    )
    last_batch_date: Mapped[date | None] = mapped_column(Date, nullable=True)
    last_batch_sent_count: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )
