"""User ORM model storing per-user Feishu identity and learning state."""

from sqlalchemy import Boolean, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.constants import DEFAULT_DAILY_PUSH_TIME, DEFAULT_TIMEZONE
from app.database.base import Base, TimestampMixin


class User(TimestampMixin, Base):
    """User profile isolated by Feishu open_id."""

    __tablename__ = "user"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    feishu_open_id: Mapped[str] = mapped_column(
        String(100), unique=True, nullable=False, index=True
    )
    feishu_union_id: Mapped[str | None] = mapped_column(String(100), nullable=True)
    nickname: Mapped[str | None] = mapped_column(String(100), nullable=True)
    current_poem_id: Mapped[int | None] = mapped_column(
        Integer,
        ForeignKey("poem.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    next_sequence_no: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    timezone: Mapped[str] = mapped_column(
        String(50), nullable=False, default=DEFAULT_TIMEZONE
    )
    push_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    push_time: Mapped[str] = mapped_column(
        String(10), nullable=False, default=DEFAULT_DAILY_PUSH_TIME
    )
