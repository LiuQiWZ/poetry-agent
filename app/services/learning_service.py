"""User-isolated learning progress service for Stage 2 foundations."""

from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.constants import STUDY_STATUSES
from app.core.exceptions import AppException, ResourceNotFoundError
from app.models.learning import LearningRecord
from app.models.poem import Poem
from app.models.user import User
from app.repositories.learning_repository import LearningRepository
from app.repositories.poem_repository import PoemRepository
from app.repositories.user_repository import UserRepository
from app.schemas.learning import (
    LearningHistoryItem,
    LearningHistoryResponse,
    LearningProgressResponse,
    LearningRecordSummary,
    ReviewItem,
    ReviewListResponse,
    UserSummary,
    WeeklyReportResponse,
)
from app.services.review_service import ReviewService
from app.services.weekly_report_service import WeeklyReportService


class LearningService:
    """Manages per-user learning focus switching and learning record progress."""

    def __init__(
        self,
        user_repo: UserRepository | None = None,
        poem_repo: PoemRepository | None = None,
        learning_repo: LearningRepository | None = None,
        review_service: ReviewService | None = None,
        weekly_report_service: WeeklyReportService | None = None,
    ) -> None:
        self.user_repo = user_repo or UserRepository()
        self.poem_repo = poem_repo or PoemRepository()
        self.learning_repo = learning_repo or LearningRepository()
        self.review_service = review_service or ReviewService()
        self.weekly_report_service = weekly_report_service or WeeklyReportService()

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

    def _resolve_target_poem(
        self, db: Session, user: User, poem_id: int | None
    ) -> Poem:
        poem: Poem | None
        if poem_id is not None:
            poem = self.poem_repo.get_by_id(db, poem_id)
        elif user.current_poem_id is not None:
            poem = self.poem_repo.get_by_id(db, user.current_poem_id)
        else:
            poem = self.poem_repo.get_next_active_from_sequence(db, user.next_sequence_no)

        if poem is None:
            raise ResourceNotFoundError("Poem not found", detail={"poem_id": poem_id})
        return poem

    def get_progress_summary(
        self, db: Session, feishu_open_id: str
    ) -> LearningProgressResponse:
        """Compute per-user learning progress and review statistics."""
        user, created = self.user_repo.get_or_create_by_open_id(db, feishu_open_id)
        if created:
            db.commit()
            db.refresh(user)

        current_poem = (
            self.poem_repo.get_by_id(db, user.current_poem_id)
            if user.current_poem_id is not None
            else None
        )
        _, total_poems = self.poem_repo.list_poems(db, skip=0, limit=1, active_only=True)
        records = self.learning_repo.list_by_user(db, user.id)
        reviews = self.review_service.get_review_items(
            db, feishu_open_id=feishu_open_id, due_only=False
        )
        current_streak, _ = self.weekly_report_service.get_user_streaks(db, user)
        return LearningProgressResponse(
            feishu_open_id=user.feishu_open_id,
            current_poem_id=current_poem.id if current_poem else None,
            current_poem_title=current_poem.title if current_poem else None,
            next_sequence_no=user.next_sequence_no,
            total_poems=total_poems,
            studied_count=len(records),
            completed_count=sum(1 for r in records if r.study_status == "COMPLETED"),
            memorized_count=sum(1 for r in records if r.memorized),
            pending_review_count=len(reviews),
            due_review_count=sum(1 for item in reviews if item["is_due"]),
            current_streak_days=current_streak,
            push_enabled=user.push_enabled,
            push_time=user.push_time,
            timezone=user.timezone,
        )

    def get_weekly_report(
        self, db: Session, feishu_open_id: str
    ) -> WeeklyReportResponse:
        """Build weekly learning report for a user."""
        return self.weekly_report_service.build_weekly_report(db, feishu_open_id)

    def get_history_with_poems(
        self, db: Session, feishu_open_id: str
    ) -> LearningHistoryResponse:
        """List user's learning history joined with poem metadata."""
        user = self.user_repo.get_by_open_id(db, feishu_open_id)
        if user is None:
            return LearningHistoryResponse(feishu_open_id=feishu_open_id, total=0, items=[])

        stmt = (
            select(LearningRecord, Poem)
            .join(Poem, Poem.id == LearningRecord.poem_id)
            .where(LearningRecord.user_id == user.id)
            .order_by(LearningRecord.study_date.desc(), LearningRecord.id.desc())
        )
        rows = db.execute(stmt).all()
        items = [
            LearningHistoryItem(
                id=rec.id,
                poem_id=poem.id,
                sequence_no=poem.sequence_no,
                title=poem.title,
                author=poem.author,
                study_date=rec.study_date,
                study_status=rec.study_status,
                memorized=rec.memorized,
                mastery_level=rec.mastery_level,
                question_count=rec.question_count,
                completed_at=rec.completed_at,
            )
            for rec, poem in rows
        ]
        return LearningHistoryResponse(
            feishu_open_id=feishu_open_id, total=len(items), items=items
        )

    def get_reviews(
        self, db: Session, feishu_open_id: str, *, due_only: bool = False
    ) -> ReviewListResponse:
        """Return pending review items for a user."""
        items = [
            ReviewItem(**item)
            for item in self.review_service.get_review_items(
                db, feishu_open_id=feishu_open_id, due_only=due_only
            )
        ]
        return ReviewListResponse(
            feishu_open_id=feishu_open_id, total=len(items), items=items
        )

    def start_learning(
        self, db: Session, *, feishu_open_id: str, poem_id: int | None = None
    ) -> LearningRecordSummary:
        """Start learning a poem and set it as current dialogue focus."""
        try:
            user, _ = self.user_repo.get_or_create_by_open_id(db, feishu_open_id)
            poem = self._resolve_target_poem(db, user, poem_id)
            now_utc = datetime.now(ZoneInfo("UTC"))
            local_date = now_utc.astimezone(ZoneInfo(user.timezone)).date()
            record, _ = self.learning_repo.create_or_get(
                db,
                user_id=user.id,
                poem_id=poem.id,
                study_date=local_date,
                study_status="LEARNING",
            )
            if record.study_status == "PUSHED":
                self.learning_repo.update_status(db, record, study_status="LEARNING")
            self.user_repo.update_progress(db, user, current_poem_id=poem.id)
            db.commit()
            db.refresh(record)
            return LearningRecordSummary.model_validate(record)
        except Exception:
            db.rollback()
            raise

    def complete_learning(
        self, db: Session, *, feishu_open_id: str, poem_id: int | None = None
    ) -> LearningRecordSummary:
        """Mark poem study completed and schedule initial spaced review if none pending."""
        try:
            user, _ = self.user_repo.get_or_create_by_open_id(db, feishu_open_id)
            poem = self._resolve_target_poem(db, user, poem_id)
            now_utc = datetime.now(ZoneInfo("UTC"))
            local_date = now_utc.astimezone(ZoneInfo(user.timezone)).date()
            record, _ = self.learning_repo.create_or_get(
                db,
                user_id=user.id,
                poem_id=poem.id,
                study_date=local_date,
                study_status="COMPLETED",
            )
            self.learning_repo.update_status(
                db,
                record,
                study_status="COMPLETED",
                mastery_level=max(2, record.mastery_level),
                completed_at=record.completed_at or now_utc,
            )
            if (
                self.review_service.review_repo.get_pending_for_user_and_poem(
                    db, user.id, poem.id
                )
                is None
            ):
                self.review_service.schedule_next_review(
                    db,
                    user=user,
                    poem_id=poem.id,
                    is_correct=True,
                    now_utc=now_utc,
                )
            db.commit()
            db.refresh(record)
            return LearningRecordSummary.model_validate(record)
        except Exception:
            db.rollback()
            raise

    def submit_memorize_result(
        self,
        db: Session,
        *,
        feishu_open_id: str,
        poem_id: int | None = None,
        memorized: bool = True,
        mastery_level: int | None = None,
    ) -> LearningRecordSummary:
        """Record memorization outcome and adjust spaced-repetition review schedule."""
        try:
            user, _ = self.user_repo.get_or_create_by_open_id(db, feishu_open_id)
            poem = self._resolve_target_poem(db, user, poem_id)
            now_utc = datetime.now(ZoneInfo("UTC"))
            local_date = now_utc.astimezone(ZoneInfo(user.timezone)).date()
            record, _ = self.learning_repo.create_or_get(
                db,
                user_id=user.id,
                poem_id=poem.id,
                study_date=local_date,
                study_status="COMPLETED" if memorized else "REVIEWING",
            )
            computed_mastery = (
                mastery_level
                if mastery_level is not None
                else (
                    min(5, max(3, record.mastery_level + 1))
                    if memorized
                    else max(1, record.mastery_level - 1)
                )
            )
            self.learning_repo.update_status(
                db,
                record,
                study_status="COMPLETED" if memorized else "REVIEWING",
                memorized=memorized,
                mastery_level=computed_mastery,
                completed_at=now_utc if memorized else record.completed_at,
            )
            self.review_service.schedule_next_review(
                db,
                user=user,
                poem_id=poem.id,
                is_correct=memorized,
                now_utc=now_utc,
            )
            db.commit()
            db.refresh(record)
            return LearningRecordSummary.model_validate(record)
        except Exception:
            db.rollback()
            raise
