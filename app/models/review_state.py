"""ReviewState ORM model storing per-user per-poem simplified SM-2 scheduling state."""

from datetime import datetime

from sqlalchemy import DateTime, Float, ForeignKey, Integer, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.core.constants import DEFAULT_SM2_EASE_FACTOR
from app.database.base import Base, utc_now


class ReviewState(Base):
    """Persists simplified SM-2 parameters per (user_id, poem_id) for dynamic intervals."""

    __tablename__ = "review_state"
    __table_args__ = (
        UniqueConstraint("user_id", "poem_id", name="uq_review_state_user_poem"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    user_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("user.id", ondelete="CASCADE"), nullable=False, index=True
    )
    poem_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("poem.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ease_factor: Mapped[float] = mapped_column(
        Float, nullable=False, default=DEFAULT_SM2_EASE_FACTOR
    )
    repetitions: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    interval_days: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    last_score: Mapped[int | None] = mapped_column(Integer, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, onupdate=utc_now, nullable=False
    )
