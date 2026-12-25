"""Poem ORM model storing verified Tang poetry knowledge base records."""

from typing import Any

from sqlalchemy import JSON, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin


class Poem(TimestampMixin, Base):
    """Canonical poem entry imported from the curated JSON knowledge base."""

    __tablename__ = "poem"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    sequence_no: Mapped[int] = mapped_column(Integer, unique=True, nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    author: Mapped[str] = mapped_column(String(100), nullable=False, index=True)
    dynasty: Mapped[str] = mapped_column(String(20), nullable=False, default="唐")
    category: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    translation: Mapped[str] = mapped_column(Text, nullable=False)
    annotations: Mapped[list[dict[str, Any]]] = mapped_column(
        JSON, nullable=False, default=list
    )
    background: Mapped[str] = mapped_column(Text, nullable=False)
    background_confidence: Mapped[str] = mapped_column(String(50), nullable=False)
    background_source: Mapped[str] = mapped_column(Text, nullable=False)
    appreciation: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[int] = mapped_column(Integer, nullable=False, default=1, index=True)
