"""User-isolated learning progress service for Stage 2 foundations."""

from datetime import datetime
import math
import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.constants import (
    MAX_DAILY_PUSH_COUNT,
    MIN_DAILY_PUSH_COUNT,
    STUDY_STATUSES,
)
from app.core.exceptions import AppException, ResourceNotFoundError
from app.models.learning import LearningRecord
from app.models.poem import Poem
from app.models.user import User
from app.repositories.learning_repository import LearningRepository
from app.repositories.poem_repository import PoemRepository
from app.repositories.user_plan_repository import UserPlanRepository
from app.repositories.user_repository import UserRepository
from app.schemas.learning import (
    AdvanceProgressResponse,
    LearningHistoryItem,
    LearningHistoryResponse,
    LearningProgressResponse,
    LearningRecordSummary,
    ReviewItem,
    ReviewListResponse,
    StudyPlanResponse,
    UserSummary,
    WeeklyReportResponse,
)
from app.services.review_service import ReviewService
from app.services.weekly_report_service import WeeklyReportService

_HHMM_RE = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")


class LearningService:
    """Manages per-user learning focus switching and learning record progress."""

    def __init__(
        self,
        user_repo: UserRepository | None = None,
        poem_repo: PoemRepository | None = None,
        learning_repo: LearningRepository | None = None,
        review_service: ReviewService | None = None,
        weekly_report_service: WeeklyReportService | None = None,
        user_plan_repo: UserPlanRepository | None = None,
    ) -> None:
        self.user_repo = user_repo or UserRepository()
        self.poem_repo = poem_repo or PoemRepository()
        self.learning_repo = learning_repo or LearningRepository()
        self.review_service = review_service or ReviewService()
        self.weekly_report_service = weekly_report_service or WeeklyReportService()
        self.user_plan_repo = user_plan_repo or UserPlanRepository()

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
        plan, plan_created = self.user_plan_repo.get_or_create_by_user_id(db, user.id)
        if plan_created:
            db.commit()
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
            daily_push_count=plan.daily_push_count,
            push_enabled=user.push_enabled,
            push_time=user.push_time,
            timezone=user.timezone,
        )

    def get_weekly_report(
        self, db: Session, feishu_open_id: str
    ) -> WeeklyReportResponse:
        """Build weekly learning report for a user."""
        return self.weekly_report_service.build_weekly_report(db, feishu_open_id)

    def get_study_plan(
        self, db: Session, feishu_open_id: str
    ) -> StudyPlanResponse:
        """Return user's customizable daily push quota, schedule, and remaining estimate."""
        user, user_created = self.user_repo.get_or_create_by_open_id(db, feishu_open_id)
        plan, plan_created = self.user_plan_repo.get_or_create_by_user_id(db, user.id)
        if user_created or plan_created:
            db.commit()
            db.refresh(user)
            db.refresh(plan)

        current_poem = (
            self.poem_repo.get_by_id(db, user.current_poem_id)
            if user.current_poem_id is not None
            else None
        )
        _, total_poems = self.poem_repo.list_poems(db, skip=0, limit=1, active_only=True)
        remaining_list = self.poem_repo.list_active_from_sequence(
            db, user.next_sequence_no, limit=max(total_poems, 1)
        )
        remaining_poems = len(remaining_list)
        est_days = (
            math.ceil(remaining_poems / max(plan.daily_push_count, 1))
            if remaining_poems > 0
            else 0
        )
        return StudyPlanResponse(
            feishu_open_id=user.feishu_open_id,
            daily_push_count=plan.daily_push_count,
            push_enabled=user.push_enabled,
            push_time=user.push_time,
            timezone=user.timezone,
            current_poem_id=current_poem.id if current_poem else None,
            current_poem_title=current_poem.title if current_poem else None,
            next_sequence_no=user.next_sequence_no,
            total_poems=total_poems,
            remaining_poems=remaining_poems,
            estimated_days_remaining=est_days,
        )

    def update_study_plan(
        self,
        db: Session,
        *,
        feishu_open_id: str,
        daily_push_count: int | None = None,
        push_enabled: bool | None = None,
        push_time: str | None = None,
        timezone: str | None = None,
    ) -> StudyPlanResponse:
        """Update user-customizable daily push quota and schedule settings."""
        if daily_push_count is not None and not (
            MIN_DAILY_PUSH_COUNT <= daily_push_count <= MAX_DAILY_PUSH_COUNT
        ):
            raise AppException(
                f"daily_push_count must be between {MIN_DAILY_PUSH_COUNT} and {MAX_DAILY_PUSH_COUNT}",
                status_code=422,
                error_code="INVALID_DAILY_PUSH_COUNT",
            )
        if push_time is not None:
            cleaned_time = push_time.strip()
            if not _HHMM_RE.match(cleaned_time):
                raise AppException(
                    f"Invalid push_time format (expected HH:MM): {push_time}",
                    status_code=422,
                    error_code="INVALID_PUSH_TIME",
                )
            push_time = cleaned_time
        if timezone is not None:
            cleaned_tz = timezone.strip()
            try:
                ZoneInfo(cleaned_tz)
            except ZoneInfoNotFoundError as exc:
                raise AppException(
                    f"Invalid timezone: {timezone}",
                    status_code=422,
                    error_code="INVALID_TIMEZONE",
                ) from exc
            timezone = cleaned_tz

        try:
            user, _ = self.user_repo.get_or_create_by_open_id(db, feishu_open_id)
            if daily_push_count is not None:
                self.user_plan_repo.set_daily_push_count(db, user.id, daily_push_count)
            if push_enabled is not None:
                user.push_enabled = push_enabled
            if push_time is not None:
                user.push_time = push_time
            if timezone is not None:
                user.timezone = timezone
            db.commit()
        except Exception:
            db.rollback()
            raise

        return self.get_study_plan(db, feishu_open_id)

    def advance_progress(
        self,
        db: Session,
        *,
        feishu_open_id: str,
        skip_count: int | None = None,
        target_sequence_no: int | None = None,
        target_title: str | None = None,
        mark_current_mastered: bool = False,
    ) -> AdvanceProgressResponse:
        """Advance or jump mainline sequence progress when user skips familiar poems."""
        try:
            user, _ = self.user_repo.get_or_create_by_open_id(db, feishu_open_id)
            previous_seq = user.next_sequence_no
            now_utc = datetime.now(ZoneInfo("UTC"))
            local_date = now_utc.astimezone(ZoneInfo(user.timezone)).date()
            self.review_service.quiz_repo.cancel_active_for_user(db, user.id)

            marked_mastered_title: str | None = None
            current_poem = (
                self.poem_repo.get_by_id(db, user.current_poem_id)
                if user.current_poem_id is not None
                else self.poem_repo.get_next_active_from_sequence(db, user.next_sequence_no)
            )
            if mark_current_mastered and current_poem is not None:
                rec, _ = self.learning_repo.create_or_get(
                    db,
                    user_id=user.id,
                    poem_id=current_poem.id,
                    study_date=local_date,
                    study_status="COMPLETED",
                )
                self.learning_repo.update_status(
                    db,
                    rec,
                    study_status="COMPLETED",
                    memorized=True,
                    mastery_level=5,
                    completed_at=rec.completed_at or now_utc,
                )
                pending_rev = self.review_service.review_repo.get_pending_for_user_and_poem(
                    db, user.id, current_poem.id
                )
                if pending_rev is not None:
                    self.review_service.review_repo.complete(
                        db,
                        pending_rev,
                        score=100,
                        review_result="MASTERED_SKIPPED",
                        completed_at=now_utc,
                    )
                marked_mastered_title = current_poem.title

            target_poem: Poem | None = None
            max_seq = self.poem_repo.get_max_active_sequence_no(db)
            if max_seq == 0:
                raise ResourceNotFoundError("No active poems in knowledge base")

            if target_title is not None and target_title.strip():
                clean_title = target_title.strip().strip("《》")
                found, _ = self.poem_repo.get_by_titles(db, [clean_title])
                if not found:
                    raise ResourceNotFoundError(
                        "Poem not found for target_title",
                        detail={"title": clean_title},
                    )
                target_poem = found[0]
            elif target_sequence_no is not None:
                target_poem = self.poem_repo.get_by_sequence_no(
                    db, target_sequence_no, active_only=True
                )
                if target_poem is None:
                    raise ResourceNotFoundError(
                        "Poem not found for target_sequence_no",
                        detail={"sequence_no": target_sequence_no},
                    )
            else:
                steps = skip_count if skip_count is not None else 1
                if (
                    current_poem is not None
                    and user.next_sequence_no <= current_poem.sequence_no + 1
                ):
                    base_seq = current_poem.sequence_no
                else:
                    base_seq = max(user.next_sequence_no - 1, 0)
                desired_seq = base_seq + steps
                target_poem = self.poem_repo.get_next_active_from_sequence(db, desired_seq)

            if target_poem is None:
                # Reached past the end of the corpus
                last_poem = self.poem_repo.get_by_sequence_no(db, max_seq, active_only=True)
                self.user_repo.update_progress(
                    db,
                    user,
                    current_poem_id=last_poem.id if last_poem else user.current_poem_id,
                    next_sequence_no=max_seq + 1,
                )
                db.commit()
                msg_prefix = (
                    f"已将《{marked_mastered_title}》标记为已掌握（掌握度 5/5）。\n"
                    if marked_mastered_title
                    else ""
                )
                return AdvanceProgressResponse(
                    feishu_open_id=user.feishu_open_id,
                    previous_sequence_no=previous_seq,
                    next_sequence_no=user.next_sequence_no,
                    current_poem_id=last_poem.id if last_poem else None,
                    current_poem_title=last_poem.title if last_poem else None,
                    current_poem_author=last_poem.author if last_poem else None,
                    current_poem_sequence_no=last_poem.sequence_no if last_poem else None,
                    marked_mastered_title=marked_mastered_title,
                    completed_corpus=True,
                    message=f"{msg_prefix}你的学习进度已推进至题库末尾（共 {max_seq} 首），可随时发送“复习列表”巩固已学篇目。",
                )

            new_next_seq = target_poem.sequence_no + 1
            self.user_repo.update_progress(
                db,
                user,
                current_poem_id=target_poem.id,
                next_sequence_no=new_next_seq,
            )
            self.learning_repo.create_or_get(
                db,
                user_id=user.id,
                poem_id=target_poem.id,
                study_date=local_date,
                study_status="LEARNING",
            )
            db.commit()
            db.refresh(user)

            parts = []
            if marked_mastered_title:
                parts.append(f"已将《{marked_mastered_title}》标记为已掌握（掌握度 5/5）。")
            parts.append(
                f"已将主线学习进度推进至第 {target_poem.sequence_no} 首《{target_poem.title}》（{target_poem.author}），"
                f"下次自动推送将从第 {new_next_seq} 首继续。"
            )
            return AdvanceProgressResponse(
                feishu_open_id=user.feishu_open_id,
                previous_sequence_no=previous_seq,
                next_sequence_no=new_next_seq,
                current_poem_id=target_poem.id,
                current_poem_title=target_poem.title,
                current_poem_author=target_poem.author,
                current_poem_sequence_no=target_poem.sequence_no,
                marked_mastered_title=marked_mastered_title,
                completed_corpus=False,
                message="\n".join(parts),
            )
        except Exception:
            db.rollback()
            raise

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
