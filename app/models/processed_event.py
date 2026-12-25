"""ProcessedEvent ORM model for Feishu event_id deduplication."""

from datetime import datetime

from sqlalchemy import DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, utc_now


class ProcessedEvent(Base):
    """Stores handled Feishu event IDs to prevent duplicate message replies."""

    __tablename__ = "processed_event"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    event_id: Mapped[str] = mapped_column(
        String(150), unique=True, nullable=False, index=True
    )
    status: Mapped[str] = mapped_column(
        String(20), nullable=False, default="RECEIVED", index=True
    )
    processed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
