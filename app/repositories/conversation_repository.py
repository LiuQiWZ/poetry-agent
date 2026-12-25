"""Repository for user-isolated multi-turn Conversation persistence."""

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.conversation import Conversation


class ConversationRepository:
    """Data access helpers for the conversation table."""

    def create_message(
        self,
        db: Session,
        *,
        user_id: int,
        poem_id: int | None,
        role: str,
        content: str,
    ) -> Conversation:
        """Persist a single user or assistant dialogue turn."""
        message = Conversation(
            user_id=user_id,
            poem_id=poem_id,
            role=role,
            content=content,
        )
        db.add(message)
        db.flush()
        return message

    def list_recent_by_user(
        self,
        db: Session,
        user_id: int,
        *,
        poem_id: int | None = None,
        limit: int = 16,
    ) -> list[Conversation]:
        """Return recent messages in chronological order (oldest first), bounded by limit."""
        filters = [Conversation.user_id == user_id]
        if poem_id is not None:
            filters.append(Conversation.poem_id == poem_id)

        stmt = (
            select(Conversation)
            .where(*filters)
            .order_by(Conversation.id.desc())
            .limit(limit)
        )
        rows = list(db.scalars(stmt).all())
        rows.reverse()
        return rows

    def list_history(
        self,
        db: Session,
        user_id: int,
        *,
        poem_id: int | None = None,
        skip: int = 0,
        limit: int = 50,
    ) -> tuple[list[Conversation], int]:
        """Return paginated conversation history ordered newest-first or chronological."""
        filters = [Conversation.user_id == user_id]
        if poem_id is not None:
            filters.append(Conversation.poem_id == poem_id)

        total = int(
            db.execute(select(func.count()).select_from(Conversation).where(*filters)).scalar_one()
        )
        stmt = (
            select(Conversation)
            .where(*filters)
            .order_by(Conversation.id.desc())
            .offset(skip)
            .limit(limit)
        )
        rows = list(db.scalars(stmt).all())
        rows.reverse()
        return rows, total
