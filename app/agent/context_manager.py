"""Layered context manager for current poem, bounded short-term history, and learning memory."""

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.integrations.llm.base import LLMMessage
from app.models.poem import Poem
from app.models.user import User
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.learning_repository import LearningRepository
from app.repositories.poem_repository import PoemRepository
from app.repositories.user_repository import UserRepository


@dataclass(slots=True)
class AgentContext:
    """Loaded three-tier context for one user turn."""

    user: User
    current_poem: Poem | None
    history_messages: list[LLMMessage]
    learning_summary: str


class ContextManager:
    """Manages per-user poem focus, conversation windowing, and learning summary."""

    MAX_HISTORY_CHARS = 6000

    def __init__(
        self,
        user_repo: UserRepository | None = None,
        poem_repo: PoemRepository | None = None,
        learning_repo: LearningRepository | None = None,
        conversation_repo: ConversationRepository | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.user_repo = user_repo or UserRepository()
        self.poem_repo = poem_repo or PoemRepository()
        self.learning_repo = learning_repo or LearningRepository()
        self.conversation_repo = conversation_repo or ConversationRepository()
        self.settings = settings or get_settings()

    def get_or_create_user(self, db: Session, feishu_open_id: str) -> User:
        """Fetch or auto-register user isolated by feishu_open_id."""
        user, created = self.user_repo.get_or_create_by_open_id(db, feishu_open_id)
        if created:
            db.flush()
        return user

    def resolve_current_poem(self, db: Session, user: User) -> Poem | None:
        """Return user's active poem, binding initial poem from next_sequence_no if unset."""
        if user.current_poem_id is not None:
            poem = self.poem_repo.get_by_id(db, user.current_poem_id)
            if poem is not None:
                return poem

        next_poem = self.poem_repo.get_next_active_from_sequence(db, user.next_sequence_no)
        if next_poem is not None:
            self.user_repo.update_progress(db, user, current_poem_id=next_poem.id)
        return next_poem

    def build_learning_summary(self, db: Session, user: User) -> str:
        """Summarize user's long-term learning and memorization progress."""
        records = self.learning_repo.list_by_user(db, user.id)
        total_studied = len(records)
        memorized_count = sum(1 for r in records if r.memorized)
        completed_count = sum(1 for r in records if r.study_status == "COMPLETED")
        return (
            f"主线下一首顺序：第 {user.next_sequence_no} 首；"
            f"已接触/学习：{total_studied} 首；"
            f"已完成：{completed_count} 首；"
            f"已背诵：{memorized_count} 首。"
        )

    def load_context(
        self,
        db: Session,
        user: User,
        *,
        history_limit: int | None = None,
    ) -> AgentContext:
        """Load current poem, bounded poem-scoped conversation turns, and learning summary."""
        current_poem = self.resolve_current_poem(db, user)
        limit = history_limit or self.settings.conversation_history_limit

        recent_rows = self.conversation_repo.list_recent_by_user(
            db,
            user.id,
            poem_id=current_poem.id if current_poem is not None else None,
            limit=limit,
        )

        # Enforce character budget from newest backwards so prompt never exceeds window.
        selected: list[LLMMessage] = []
        char_count = 0
        for row in reversed(recent_rows):
            msg_len = len(row.content)
            if selected and char_count + msg_len > self.MAX_HISTORY_CHARS:
                break
            selected.append(LLMMessage(role=row.role, content=row.content))
            char_count += msg_len
        selected.reverse()

        summary = self.build_learning_summary(db, user)
        return AgentContext(
            user=user,
            current_poem=current_poem,
            history_messages=selected,
            learning_summary=summary,
        )

    def save_turn(
        self,
        db: Session,
        *,
        user: User,
        poem: Poem | None,
        user_message: str,
        assistant_message: str,
        increment_question_count: bool = True,
    ) -> None:
        """Persist user and assistant messages and increment per-poem question count."""
        poem_id = poem.id if poem is not None else None
        self.conversation_repo.create_message(
            db,
            user_id=user.id,
            poem_id=poem_id,
            role="user",
            content=user_message,
        )
        self.conversation_repo.create_message(
            db,
            user_id=user.id,
            poem_id=poem_id,
            role="assistant",
            content=assistant_message,
        )

        if increment_question_count and poem is not None:
            record = self.learning_repo.get_by_user_and_poem(db, user.id, poem.id)
            if record is not None:
                record.question_count += 1
                db.flush()
