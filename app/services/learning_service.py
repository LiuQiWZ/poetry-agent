"""User-isolated learning progress service for Stage 2 foundations."""

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.constants import STUDY_STATUSES
from app.core.exceptions import AppException, ResourceNotFoundError
from app.models.learning import LearningRecord
from app.models.user import User
from app.repositories.learning_repository import LearningRepository
from app.repositories.poem_repository import PoemRepository
from app.repositories.user_repository import UserRepository
from app.schemas.learning import LearningRecordSummary, UserSummary


class LearningService:
    """Manages per-user learning focus switching and learning record progress."""

    def __init__(
        self,
        user_repo: UserRepository | None = None,
        poem_repo: PoemRepository | None = None,
        learning_repo: LearningRepository | None = None,
    ) -> None:
        self.user_repo = user_repo or UserRepository()
        self.poem_repo = poem_repo or PoemRepository()
        self.learning_repo = learning_repo or LearningRepository()

    def get_or_create_user(self, db: Session, feishu_open_id: str) -> UserSummary:
        """Fetch or auto-register a user isolated by feishu_open_id."""
        user, created = self.user_repo.get_or_create_by_open_id(db, feishu_open_id)
        if created:
            db.commit()
            db.refresh(user)
        return UserSummary.model_validate(user)

    def switch_current_poem(
        self, db: Session, feishu_open_id: str, poem_id: int
    ) -> User:
        """Switch current dialogue poem focus without altering next_sequence_no."""
        poem = self.poem_repo.get_by_id(db, poem_id)
        if poem is None:
            raise ResourceNotFoundError("Poem not found", detail={"poem_id": poem_id})

        try:
            user, _ = self.user_repo.get_or_create_by_open_id(db, feishu_open_id)
            self.user_repo.update_progress(db, user, current_poem_id=poem.id)
            db.commit()
            db.refresh(user)
            return user
        except Exception:
            db.rollback()
            raise

    def record_study_progress(
        self,
        db: Session,
        *,
        feishu_open_id: str,
        poem_id: int,
        study_status: str = "LEARNING",
        memorized: bool | None = None,
        mastery_level: int | None = None,
    ) -> LearningRecordSummary:
        """Create or update a user's learning record for a specific poem."""
        if study_status not in STUDY_STATUSES:
            raise AppException(
                f"Invalid study_status: {study_status}",
                status_code=422,
                error_code="INVALID_STUDY_STATUS",
            )
        if mastery_level is not None and not (0 <= mastery_level <= 5):
            raise AppException(
                "mastery_level must be between 0 and 5",
                status_code=422,
                error_code="INVALID_MASTERY_LEVEL",
            )

        poem = self.poem_repo.get_by_id(db, poem_id)
        if poem is None:
            raise ResourceNotFoundError("Poem not found", detail={"poem_id": poem_id})

        try:
            user, _ = self.user_repo.get_or_create_by_open_id(db, feishu_open_id)
            now_utc = datetime.now(ZoneInfo("UTC"))
            local_date = now_utc.astimezone(ZoneInfo(user.timezone)).date()
            record, _ = self.learning_repo.create_or_get(
                db,
                user_id=user.id,
                poem_id=poem.id,
                study_date=local_date,
                study_status=study_status,
            )
            completed_at = now_utc if study_status == "COMPLETED" else record.completed_at
            self.learning_repo.update_status(
                db,
                record,
                study_status=study_status,
                memorized=memorized,
                mastery_level=mastery_level,
                completed_at=completed_at,
            )
            db.commit()
            db.refresh(record)
            return LearningRecordSummary.model_validate(record)
        except Exception:
            db.rollback()
            raise

    def list_user_records(
        self, db: Session, feishu_open_id: str
    ) -> list[LearningRecord]:
        """List learning records isolated strictly to the requested user."""
        user = self.user_repo.get_by_open_id(db, feishu_open_id)
        if user is None:
            return []
        return self.learning_repo.list_by_user(db, user.id)
