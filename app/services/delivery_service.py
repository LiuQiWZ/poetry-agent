"""Idempotent daily poem delivery service with retry limits, timeout safety, and recovery."""

from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import ResourceNotFoundError
from app.core.logger import get_logger
from app.database.base import utc_now
from app.integrations.feishu.client import FeishuClient, FeishuSendResult
from app.integrations.feishu.message_builder import (
    build_daily_poem_card,
    build_daily_poem_fallback_text,
)
from app.models.delivery import DeliveryRecord
from app.models.user import User
from app.repositories.delivery_repository import DeliveryRepository
from app.repositories.learning_repository import LearningRepository
from app.repositories.poem_repository import PoemRepository
from app.repositories.review_repository import ReviewRepository
from app.repositories.user_plan_repository import UserPlanRepository
from app.repositories.user_repository import UserRepository
from app.services.tts_service import TTSService

logger = get_logger(__name__)


@dataclass(slots=True)
class DeliveryUserOutcome:
    """Outcome of attempting daily delivery for one user."""

    feishu_open_id: str
    status: str  # SENT | SKIPPED | FAILED | UNCERTAIN
    reason: str = ""
    poem_id: int | None = None
    sequence_no: int | None = None
    delivery_id: int | None = None


@dataclass(slots=True)
class DeliveryBatchSummary:
    """Aggregated outcome across all eligible users in a scan or trigger."""

    checked_users: int = 0
    sent: int = 0
    skipped: int = 0
    failed: int = 0
    uncertain: int = 0
    outcomes: list[DeliveryUserOutcome] = field(default_factory=list)


class DeliveryService:
    """Orchestrates daily Rich poem pushes, idempotency, retries, and startup recovery."""

    def __init__(
        self,
        *,
        feishu_client: FeishuClient | None = None,
        settings: Settings | None = None,
        user_repo: UserRepository | None = None,
        poem_repo: PoemRepository | None = None,
        delivery_repo: DeliveryRepository | None = None,
        learning_repo: LearningRepository | None = None,
        review_repo: ReviewRepository | None = None,
        tts_service: TTSService | None = None,
        user_plan_repo: UserPlanRepository | None = None,
    ) -> None:
        self.settings = settings or get_settings()
        self.feishu_client = feishu_client or FeishuClient(settings=self.settings)
        self.user_repo = user_repo or UserRepository()
        self.poem_repo = poem_repo or PoemRepository()
        self.delivery_repo = delivery_repo or DeliveryRepository()
        self.learning_repo = learning_repo or LearningRepository()
        self.review_repo = review_repo or ReviewRepository()
        self.tts_service = tts_service or TTSService(settings=self.settings)
        self.user_plan_repo = user_plan_repo or UserPlanRepository()

    def deliver_daily_poem_for_user(
        self,
        db: Session,
        user: User,
        *,
        now_utc: datetime | None = None,
        force: bool = False,
    ) -> DeliveryUserOutcome:
        """Idempotently push today's poem to one user and advance sequence only on success."""
        current_utc = now_utc or utc_now()
        user_tz = ZoneInfo(user.timezone or self.settings.app_timezone)
        local_dt = current_utc.astimezone(user_tz)
        scheduled_date = local_dt.date()

        if not force and local_dt.strftime("%H:%M") < user.push_time:
            return DeliveryUserOutcome(
                feishu_open_id=user.feishu_open_id,
                status="SKIPPED",
                reason="NOT_DUE",
            )

        existing = self.delivery_repo.get_by_user_and_date(db, user.id, scheduled_date)
        if existing is not None:
            if existing.status == "SUCCESS":
                return DeliveryUserOutcome(
                    feishu_open_id=user.feishu_open_id,
                    status="SKIPPED",
                    reason="ALREADY_SENT",
                    poem_id=existing.poem_id,
                    delivery_id=existing.id,
                )
            if existing.status == "UNCERTAIN" and not force:
                logger.warning(
                    "Delivery uncertain for user=%s date=%s; awaiting manual verification",
                    user.feishu_open_id,
                    scheduled_date,
                )
                return DeliveryUserOutcome(
                    feishu_open_id=user.feishu_open_id,
                    status="SKIPPED",
                    reason="UNCERTAIN_NEEDS_CHECK",
                    poem_id=existing.poem_id,
                    delivery_id=existing.id,
                )
            if (
                existing.status == "FAILED"
                and existing.retry_count >= self.settings.daily_push_max_retries
                and not force
            ):
                logger.warning(
                    "Max retries reached for user=%s date=%s (retries=%s)",
                    user.feishu_open_id,
                    scheduled_date,
                    existing.retry_count,
                )
                return DeliveryUserOutcome(
                    feishu_open_id=user.feishu_open_id,
                    status="SKIPPED",
                    reason="MAX_RETRIES_EXCEEDED",
                    poem_id=existing.poem_id,
                    delivery_id=existing.id,
                )

        plan, _ = self.user_plan_repo.get_or_create_by_user_id(db, user.id)
        target_count = max(1, plan.daily_push_count)
        already_sent_today = (
            plan.last_batch_sent_count if plan.last_batch_date == scheduled_date else 0
        )
        remaining_count = max(1, target_count - already_sent_today)

        if target_count == 1 and existing is not None:
            retry_poem = self.poem_repo.get_by_id(db, existing.poem_id)
            poems_to_send = [retry_poem] if retry_poem is not None else []
        else:
            poems_to_send = self.poem_repo.list_active_from_sequence(
                db, user.next_sequence_no, limit=remaining_count
            )

        if not poems_to_send:
            return DeliveryUserOutcome(
                feishu_open_id=user.feishu_open_id,
                status="SKIPPED",
                reason="NO_MORE_POEMS",
            )

        delivery, _ = self.delivery_repo.create_pending_or_get(
            db,
            user_id=user.id,
            poem_id=poems_to_send[0].id,
            scheduled_date=scheduled_date,
        )
        delivery.status = "PENDING"
        db.commit()

        due_rows = self.review_repo.list_pending_by_user(
            db, user.id, due_on_or_before=scheduled_date
        )
        due_reviews = [
            {
                "poem_id": review_poem.id,
                "sequence_no": review_poem.sequence_no,
                "title": review_poem.title,
                "author": review_poem.author,
                "review_date": review_rec.review_date.isoformat(),
            }
            for review_rec, review_poem in due_rows
        ]

        last_sent_poem = poems_to_send[0]
        for idx, poem in enumerate(poems_to_send):
            item_due_reviews = due_reviews if idx == 0 else None
            card_json = build_daily_poem_card(poem, due_reviews=item_due_reviews)
            fallback_text = build_daily_poem_fallback_text(
                poem, due_reviews=item_due_reviews
            )
            send_res = self.feishu_client.send_card(
                user.feishu_open_id,
                card_json,
                fallback_text=fallback_text,
            )

            if not send_res.success:
                delivery.retry_count += 1
                delivery.error_message = (
                    send_res.error_message or "Unknown send failure"
                )[:1000]
                if send_res.is_timeout:
                    delivery.status = "UNCERTAIN"
                    db.commit()
                    logger.warning(
                        "Daily poem delivery timed out (UNCERTAIN): user=%s poem_id=%s seq=%s",
                        user.feishu_open_id,
                        poem.id,
                        poem.sequence_no,
                    )
                    return DeliveryUserOutcome(
                        feishu_open_id=user.feishu_open_id,
                        status="UNCERTAIN",
                        reason="TIMEOUT_UNCERTAIN",
                        poem_id=poem.id,
                        sequence_no=poem.sequence_no,
                        delivery_id=delivery.id,
                    )

                delivery.status = "FAILED"
                db.commit()
                logger.error(
                    "Daily poem delivery failed: user=%s poem_id=%s retries=%s err=%s",
                    user.feishu_open_id,
                    poem.id,
                    delivery.retry_count,
                    delivery.error_message,
                )
                return DeliveryUserOutcome(
                    feishu_open_id=user.feishu_open_id,
                    status="FAILED",
                    reason="SEND_FAILED",
                    poem_id=poem.id,
                    sequence_no=poem.sequence_no,
                    delivery_id=delivery.id,
                )

            self.learning_repo.create_or_get(
                db,
                user_id=user.id,
                poem_id=poem.id,
                study_date=scheduled_date,
                study_status="PUSHED",
            )
            self.user_repo.update_progress(
                db,
                user,
                current_poem_id=poem.id,
                next_sequence_no=poem.sequence_no + 1,
            )
            self.user_plan_repo.record_batch_item_sent(db, plan, scheduled_date)
            last_sent_poem = poem

            if self.settings.daily_push_with_audio and self.settings.tts_enabled:
                try:
                    audio = self.tts_service.get_or_synthesize_poem_audio(
                        poem, prefer_opus=True
                    )
                    audio_res = self.feishu_client.send_audio_bytes(
                        user.feishu_open_id,
                        audio_bytes=audio.audio_bytes,
                        audio_format=audio.audio_format,
                        file_name=audio.file_name,
                        duration_ms=audio.duration_ms,
                    )
                    if not audio_res.success:
                        logger.warning(
                            "Optional daily audio push failed (user=%s poem_id=%s): %s",
                            user.feishu_open_id,
                            poem.id,
                            audio_res.error_message,
                        )
                except Exception as exc:
                    logger.warning(
                        "Optional daily audio synthesis failed (user=%s poem_id=%s): %s",
                        user.feishu_open_id,
                        poem.id,
                        exc,
                    )
            db.commit()

        delivery.status = "SUCCESS"
        delivery.push_time = current_utc
        delivery.error_message = None
        db.commit()
        logger.info(
            "Daily poem delivered: user=%s count=%s last_poem_id=%s last_seq=%s date=%s",
            user.feishu_open_id,
            len(poems_to_send),
            last_sent_poem.id,
            last_sent_poem.sequence_no,
            scheduled_date,
        )
        return DeliveryUserOutcome(
            feishu_open_id=user.feishu_open_id,
            status="SENT",
            reason="OK",
            poem_id=last_sent_poem.id,
            sequence_no=last_sent_poem.sequence_no,
            delivery_id=delivery.id,
        )

    def run_scheduled_scan(
        self,
        db: Session,
        *,
        now_utc: datetime | None = None,
        target_open_id: str | None = None,
        force: bool = False,
    ) -> DeliveryBatchSummary:
        """Scan enabled users (or a single target user) and deliver due daily poems."""
        summary = DeliveryBatchSummary()
        if not self.settings.daily_push_enabled and not force:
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
                outcome = self.deliver_daily_poem_for_user(
                    db, user, now_utc=now_utc, force=force
                )
            except Exception as exc:
                db.rollback()
                logger.exception(
                    "Unexpected error delivering daily poem for user=%s: %s",
                    user.feishu_open_id,
                    exc,
                )
                outcome = DeliveryUserOutcome(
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

    def recover_pending_tasks(
        self, db: Session, *, now_utc: datetime | None = None
    ) -> DeliveryBatchSummary:
        """On startup, recover today's due/pending/retryable deliveries (at most 1 poem/user)."""
        return self.run_scheduled_scan(db, now_utc=now_utc, force=False)

    def send_test_push(
        self,
        db: Session,
        *,
        feishu_open_id: str,
        sequence_no: int | None = None,
    ) -> tuple[FeishuSendResult, int]:
        """Send a one-off Rich test push without creating delivery_record or advancing progress."""
        poem = (
            self.poem_repo.get_by_sequence_no(db, sequence_no)
            if sequence_no is not None
            else self.poem_repo.get_next_active_from_sequence(db, 1)
        )
        if poem is None:
            raise ResourceNotFoundError(
                "Poem not found for test push",
                detail={"sequence_no": sequence_no or 1},
            )

        card_json = build_daily_poem_card(poem)
        fallback_text = build_daily_poem_fallback_text(poem)
        result = self.feishu_client.send_card(
            feishu_open_id,
            card_json,
            fallback_text=fallback_text,
        )
        return result, poem.sequence_no

    def list_recent_deliveries(
        self,
        db: Session,
        *,
        limit: int = 50,
        status: str | None = None,
        feishu_open_id: str | None = None,
    ) -> list[DeliveryRecord]:
        """Fetch recent delivery records for admin inspection."""
        user_id = None
        if feishu_open_id:
            user = self.user_repo.get_by_open_id(db, feishu_open_id)
            if user is None:
                return []
            user_id = user.id
        return self.delivery_repo.list_recent(
            db, limit=limit, user_id=user_id, status=status
        )
