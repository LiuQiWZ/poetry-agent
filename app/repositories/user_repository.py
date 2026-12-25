"""Repository for User lookup, auto-registration, and progress updates."""

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.constants import DEFAULT_DAILY_PUSH_TIME, DEFAULT_TIMEZONE
from app.models.user import User


class UserRepository:
    """Data access helpers for user profiles isolated by feishu_open_id."""

    def get_by_id(self, db: Session, user_id: int) -> User | None:
        """Fetch a user by internal primary key."""
        return db.get(User, user_id)

    def get_by_open_id(self, db: Session, feishu_open_id: str) -> User | None:
        """Fetch a user by Feishu open_id."""
        stmt = select(User).where(User.feishu_open_id == feishu_open_id)
        return db.scalar(stmt)

    def get_or_create_by_open_id(
        self,
        db: Session,
        feishu_open_id: str,
        *,
        feishu_union_id: str | None = None,
        nickname: str | None = None,
        timezone: str = DEFAULT_TIMEZONE,
        push_time: str = DEFAULT_DAILY_PUSH_TIME,
    ) -> tuple[User, bool]:
        """Return existing user or create a new user starting at sequence_no=1."""
        existing = self.get_by_open_id(db, feishu_open_id)
        if existing is not None:
            if feishu_union_id and not existing.feishu_union_id:
                existing.feishu_union_id = feishu_union_id
                db.flush()
            return existing, False

        user = User(
            feishu_open_id=feishu_open_id,
            feishu_union_id=feishu_union_id,
            nickname=nickname,
            next_sequence_no=1,
            timezone=timezone,
            push_enabled=True,
            push_time=push_time,
        )
        db.add(user)
        db.flush()
        return user, True

    def list_push_enabled_users(self, db: Session) -> list[User]:
        """Return all users who have daily poem push enabled."""
        stmt = select(User).where(User.push_enabled.is_(True)).order_by(User.id.asc())
        return list(db.scalars(stmt).all())

    def update_progress(
        self,
        db: Session,
        user: User,
        *,
        current_poem_id: int | None = None,
        next_sequence_no: int | None = None,
    ) -> User:
        """Update user current poem focus and/or next official sequence number."""
        if current_poem_id is not None:
            user.current_poem_id = current_poem_id
        if next_sequence_no is not None:
            user.next_sequence_no = next_sequence_no
        db.flush()
        return user
