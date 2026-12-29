"""Weekly learning report aggregation, streak calculation, and idempotent Sunday push."""

from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import ResourceNotFoundError
from app.core.logger import get_logger
from app.database.base import utc_now
from app.integrations.feishu.message_builder import (
    build_weekly_report_card,
    build_weekly_report_fallback_text,
)

if TYPE_CHECKING:
    from app.integrations.feishu.client import FeishuClient
from app.models.conversation import Conversation
from app.models.learning import LearningRecord
from app.models.poem import Poem
from app.models.quiz_session import QuizSession
from app.models.review import ReviewRecord
from app.models.user import User
from app.repositories.learning_repository import LearningRepository
from app.repositories.review_repository import ReviewRepository
from app.repositories.user_repository import UserRepository
from app.repositories.weekly_report_repository import WeeklyReportRepository
from app.schemas.learning import WeeklyFocusReviewItem, WeeklyReportResponse

logger = get_logger(__name__)


def to_local_date(dt: datetime, user_tz: ZoneInfo) -> date:
    """Convert a naive-UTC or timezone-aware datetime to a user-local date."""
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(user_tz).date()


def compute_streaks(
    active_dates: set[date], today: date
) -> tuple[int, int]:
    """Return (current_streak_days, longest_streak_days) from active local dates."""
    if not active_dates:
        return 0, 0

    current_streak = 0
    cursor: date | None = None
    if today in active_dates:
        cursor = today
    elif (today - timedelta(days=1)) in active_dates:
        cursor = today - timedelta(days=1)

    while cursor is not None and cursor in active_dates:
        current_streak += 1
        cursor -= timedelta(days=1)

    sorted_dates = sorted(active_dates)
    longest_streak = 1
    run = 1
    for prev_d, curr_d in zip(sorted_dates, sorted_dates[1:]):
        if curr_d == prev_d + timedelta(days=1):
            run += 1
            if run > longest_streak:
                longest_streak = run
        else:
            run = 1

    return current_streak, longest_streak


@dataclass(slots=True)
class WeeklyPushUserOutcome:
    """Outcome of attempting weekly report push for one user."""

    feishu_open_id: str
    status: str  # SENT | SKIPPED | FAILED | UNCERTAIN
    reason: str = ""
    report_id: int | None = None


@dataclass(slots=True)
class WeeklyPushBatchSummary:
    """Aggregated outcome across all eligible users in a weekly report scan."""

    checked_users: int = 0
    sent: int = 0
    skipped: int = 0
    failed: int = 0
    uncertain: int = 0
    outcomes: list[WeeklyPushUserOutcome] = field(default_factory=list)


class WeeklyReportService:
    """Computes study streaks, generates weekly learning reports, and pushes idempotently."""

    def __init__(
        self,
        *,
        feishu_client: "FeishuClient | None" = None,
        settings: Settings | None = None,
        user_repo: UserRepository | None = None,
        learning_repo: LearningRepository | None = None,
        review_repo: ReviewRepository | None = None,
        weekly_report_repo: WeeklyReportRepository | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        if feishu_client is not None:
            self.feishu_client = feishu_client
        else:
            from app.integrations.feishu.client import FeishuClient

            self.feishu_client = FeishuClient(settings=self.settings)
        self.user_repo = user_repo or UserRepository()
        self.learning_repo = learning_repo or LearningRepository()
        self.review_repo = review_repo or ReviewRepository()
        self.weekly_report_repo = weekly_report_repo or WeeklyReportRepository()

    def get_user_active_study_dates(
        self, db: Session, user: User
    ) -> set[date]:
        """Collect all local dates where the user engaged in active study/quiz/review/Q&A."""
        user_tz = ZoneInfo(user.timezone or self.settings.app_timezone)
        active_dates: set[date] = set()

        for rec in self.learning_repo.list_by_user(db, user.id):
            if rec.study_status != "PUSHED" or rec.memorized or rec.question_count > 0:
                active_dates.add(rec.study_date)
            if rec.completed_at is not None:
                active_dates.add(to_local_date(rec.completed_at, user_tz))

        quiz_stmt = select(QuizSession.completed_at).where(
            QuizSession.user_id == user.id,
            QuizSession.status == "COMPLETED",
            QuizSession.completed_at.is_not(None),
        )
        for completed_at in db.scalars(quiz_stmt).all():
            if completed_at is not None:
                active_dates.add(to_local_date(completed_at, user_tz))

        review_stmt = select(ReviewRecord.completed_at).where(
            ReviewRecord.user_id == user.id,
            ReviewRecord.review_status == "COMPLETED",
            ReviewRecord.completed_at.is_not(None),
        )
        for completed_at in db.scalars(review_stmt).all():
            if completed_at is not None:
                active_dates.add(to_local_date(completed_at, user_tz))

        conv_stmt = select(Conversation.created_at).where(
            Conversation.user_id == user.id,
            Conversation.role == "user",
        )
        for created_at in db.scalars(conv_stmt).all():
            if created_at is not None:
                active_dates.add(to_local_date(created_at, user_tz))

        return active_dates

    def get_user_streaks(
        self,
        db: Session,
        user: User,
        *,
        now_utc: datetime | None = None,
    ) -> tuple[int, int]:
        """Compute (current_streak_days, longest_streak_days) for a user."""
        current_utc = now_utc or utc_now()
        user_tz = ZoneInfo(user.timezone or self.settings.app_timezone)
        local_today = current_utc.astimezone(user_tz).date()
        active_dates = self.get_user_active_study_dates(db, user)
        return compute_streaks(active_dates, local_today)

    @staticmethod
    def format_weekly_report_text(report: WeeklyReportResponse) -> str:
        """Render a readable plain-text weekly learning report."""
        lines = [
            f"【每周唐诗学习报告（{report.week_start_date.isoformat()} ~ {report.week_end_date.isoformat()}）】",
            f"- 连续学习打卡：{report.current_streak_days} 天（历史最长：{report.longest_streak_days} 天）",
            f"- 本周新学/接触：{report.new_studied_count} 首",
            f"- 本周完成/已背诵：{report.completed_count} 首 / 累计已背 {report.memorized_count} 首",
            (
                f"- 本周背诵测试：共 {report.quiz_total} 次，"
                f"通过 {report.quiz_passed} 次（通过率 {report.quiz_pass_rate:.1f}%）"
            ),
            f"- 本周完成复习：{report.review_completed_count} 次",
            f"- 当前待复习：{report.pending_review_count} 首（其中已到期：{report.due_review_count} 首）",
        ]
        if report.focus_reviews:
            lines.append("\n【待复习重点推荐】")
            for item in report.focus_reviews:
                due_tag = "已到期" if item.is_due else f"计划 {item.review_date.isoformat()}"
                lines.append(
                    f"- 《{item.title}》（{item.author} · {due_tag} · 掌握度 {item.mastery_level}/5）"
                )
            lines.append("\n提示：发送“切换到《诗名》”再发送“考考我”即可开始巩固复习。")
        else:
            lines.append("\n本周复习节奏很好，暂无积压待复习篇目，继续保持！")
        return "\n".join(lines)

    def build_weekly_report(
        self,
        db: Session,
        feishu_open_id: str,
        *,
        now_utc: datetime | None = None,
    ) -> WeeklyReportResponse:
        """Aggregate weekly study, quiz pass rate, streak, and priority review stats."""
        user, created = self.user_repo.get_or_create_by_open_id(db, feishu_open_id)
        if created:
            db.commit()
            db.refresh(user)

        current_utc = now_utc or utc_now()
        user_tz = ZoneInfo(user.timezone or self.settings.app_timezone)
        local_today = current_utc.astimezone(user_tz).date()
        week_start = local_today - timedelta(days=local_today.weekday())
        week_end = week_start + timedelta(days=6)

        records = self.learning_repo.list_by_user(db, user.id)
        mastery_by_poem = {rec.poem_id: rec.mastery_level for rec in records}

        new_studied_count = sum(
            1 for rec in records if week_start <= rec.study_date <= week_end
        )
        completed_count = sum(
            1
            for rec in records
            if rec.completed_at is not None
            and week_start <= to_local_date(rec.completed_at, user_tz) <= week_end
        )
        memorized_count = sum(1 for rec in records if rec.memorized)

        quiz_stmt = select(QuizSession).where(
            QuizSession.user_id == user.id,
            QuizSession.status == "COMPLETED",
            QuizSession.completed_at.is_not(None),
        )
        quiz_rows = [
            q
            for q in db.scalars(quiz_stmt).all()
            if q.completed_at is not None
            and week_start <= to_local_date(q.completed_at, user_tz) <= week_end
        ]
        quiz_total = len(quiz_rows)
        quiz_passed = sum(
            1
            for q in quiz_rows
            if (q.quiz_type == "MEANING" and (q.score or 0) >= 60)
            or (q.quiz_type != "MEANING" and (q.score or 0) >= 100)
        )
        quiz_pass_rate = (
            round((quiz_passed / quiz_total) * 100, 1) if quiz_total > 0 else 0.0
        )

        review_done_stmt = select(ReviewRecord.completed_at).where(
            ReviewRecord.user_id == user.id,
            ReviewRecord.review_status == "COMPLETED",
            ReviewRecord.completed_at.is_not(None),
        )
        review_completed_count = sum(
            1
            for completed_at in db.scalars(review_done_stmt).all()
            if completed_at is not None
            and week_start <= to_local_date(completed_at, user_tz) <= week_end
        )

        pending_rows = self.review_repo.list_pending_by_user(db, user.id)
        pending_review_count = len(pending_rows)
        due_review_count = sum(
            1 for rec, _ in pending_rows if rec.review_date <= local_today
        )
        sorted_pending = sorted(
            pending_rows,
            key=lambda pair: (
                0 if pair[0].review_date <= local_today else 1,
                pair[0].review_date,
                mastery_by_poem.get(pair[1].id, 0),
                pair[1].sequence_no,
            ),
        )
        focus_reviews = [
            WeeklyFocusReviewItem(
                poem_id=poem.id,
                sequence_no=poem.sequence_no,
                title=poem.title,
                author=poem.author,
                review_date=rec.review_date,
                is_due=rec.review_date <= local_today,
                mastery_level=mastery_by_poem.get(poem.id, 0),
            )
            for rec, poem in sorted_pending[:5]
        ]

        current_streak, longest_streak = self.get_user_streaks(
            db, user, now_utc=current_utc
        )

        prelim = WeeklyReportResponse(
            feishu_open_id=user.feishu_open_id,
            week_start_date=week_start,
            week_end_date=week_end,
            current_streak_days=current_streak,
            longest_streak_days=longest_streak,
            new_studied_count=new_studied_count,
            completed_count=completed_count,
            memorized_count=memorized_count,
            quiz_total=quiz_total,
            quiz_passed=quiz_passed,
            quiz_pass_rate=quiz_pass_rate,
            review_completed_count=review_completed_count,
            pending_review_count=pending_review_count,
            due_review_count=due_review_count,
            focus_reviews=focus_reviews,
            report_text="",
        )
        prelim.report_text = self.format_weekly_report_text(prelim)
        return prelim

    def deliver_weekly_report_for_user(
        self,
        db: Session,
        user: User,
        *,
        now_utc: datetime | None = None,
        force: bool = False,
    ) -> WeeklyPushUserOutcome:
        """Idempotently push this week's learning report to one user when due."""
        current_utc = now_utc or utc_now()
        user_tz = ZoneInfo(user.timezone or self.settings.app_timezone)
        local_dt = current_utc.astimezone(user_tz)

        if not force:
            if local_dt.weekday() != self.settings.weekly_report_weekday:
                return WeeklyPushUserOutcome(
                    feishu_open_id=user.feishu_open_id,
                    status="SKIPPED",
                    reason="NOT_REPORT_DAY",
                )
            if local_dt.strftime("%H:%M") < self.settings.weekly_report_time:
                return WeeklyPushUserOutcome(
                    feishu_open_id=user.feishu_open_id,
                    status="SKIPPED",
                    reason="NOT_DUE",
                )

        local_today = local_dt.date()
        week_start = local_today - timedelta(days=local_today.weekday())
        week_end = week_start + timedelta(days=6)

        existing = self.weekly_report_repo.get_by_user_and_week(
            db, user.id, week_start
        )
        if existing is not None:
            if existing.status == "SUCCESS":
                return WeeklyPushUserOutcome(
                    feishu_open_id=user.feishu_open_id,
                    status="SKIPPED",
                    reason="ALREADY_SENT",
                    report_id=existing.id,
                )
            if existing.status == "UNCERTAIN" and not force:
                return WeeklyPushUserOutcome(
                    feishu_open_id=user.feishu_open_id,
                    status="SKIPPED",
                    reason="UNCERTAIN_NEEDS_CHECK",
                    report_id=existing.id,
                )
            if (
                existing.status == "FAILED"
                and existing.retry_count >= self.settings.weekly_report_max_retries
                and not force
            ):
                return WeeklyPushUserOutcome(
                    feishu_open_id=user.feishu_open_id,
                    status="SKIPPED",
                    reason="MAX_RETRIES_EXCEEDED",
                    report_id=existing.id,
                )

        report = self.build_weekly_report(
            db, user.feishu_open_id, now_utc=current_utc
        )
        record, _ = self.weekly_report_repo.create_pending_or_get(
            db,
            user_id=user.id,
            week_start_date=week_start,
            week_end_date=week_end,
        )
        record.status = "PENDING"
        db.commit()

        card_json = build_weekly_report_card(report)
        fallback_text = build_weekly_report_fallback_text(report)
        send_res = self.feishu_client.send_card(
            user.feishu_open_id,
            card_json,
            fallback_text=fallback_text,
        )

        if send_res.success:
            record.status = "SUCCESS"
            record.sent_at = current_utc
            record.error_message = None
            db.commit()
            logger.info(
                "Weekly report delivered: user=%s week_start=%s",
                user.feishu_open_id,
                week_start,
            )
            return WeeklyPushUserOutcome(
                feishu_open_id=user.feishu_open_id,
                status="SENT",
                reason="OK",
                report_id=record.id,
            )

        record.retry_count += 1
        record.error_message = (send_res.error_message or "Unknown send failure")[:1000]
        if send_res.is_timeout:
            record.status = "UNCERTAIN"
            db.commit()
            return WeeklyPushUserOutcome(
                feishu_open_id=user.feishu_open_id,
                status="UNCERTAIN",
                reason="TIMEOUT_UNCERTAIN",
                report_id=record.id,
            )

        record.status = "FAILED"
        db.commit()
        return WeeklyPushUserOutcome(
            feishu_open_id=user.feishu_open_id,
            status="FAILED",
            reason="SEND_FAILED",
            report_id=record.id,
        )

    def run_scheduled_scan(
        self,
        db: Session,
        *,
        now_utc: datetime | None = None,
        target_open_id: str | None = None,
        force: bool = False,
    ) -> WeeklyPushBatchSummary:
        """Scan push-enabled users and deliver due weekly learning reports."""
        summary = WeeklyPushBatchSummary()
        if not self.settings.weekly_report_enabled and not force:
            return summary

        if target_open_id:
            user = self.user_repo.get_by_open_id(db, target_open_id)
            if user is None:
                raise ResourceNotFoundError(
                    "User not found", detail={"feishu_open_id": target_open_id}
                )
            users = [user] if (user.push_enabled or force) else []
        else:
            users = self.user_repo.list_push_enabled_users(db)

        summary.checked_users = len(users)
        for user in users:
            try:
                outcome = self.deliver_weekly_report_for_user(
                    db, user, now_utc=now_utc, force=force
                )
            except Exception as exc:
                db.rollback()
                logger.exception(
                    "Unexpected error delivering weekly report for user=%s: %s",
                    user.feishu_open_id,
                    exc,
                )
                outcome = WeeklyPushUserOutcome(
                    feishu_open_id=user.feishu_open_id,
                    status="FAILED",
                    reason="UNEXPECTED_ERROR",
                )

            summary.outcomes.append(outcome)
            if outcome.status == "SENT":
                summary.sent += 1
            elif outcome.status == "SKIPPED":
                summary.skipped += 1
            elif outcome.status == "UNCERTAIN":
                summary.uncertain += 1
            else:
                summary.failed += 1

        return summary
