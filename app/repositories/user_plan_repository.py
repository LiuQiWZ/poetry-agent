"""Repository for per-user customizable study plan and daily push quota."""

from datetime import date

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.constants import DEFAULT_DAILY_PUSH_COUNT
from app.models.user_study_plan import UserStudyPlan


class UserPlanRepository:
    """Data access helpers for user_study_plan."""

    def get_by_user_id(self, db: Session, user_id: int) -> UserStudyPlan | None:
        """Fetch study plan for a user, if created."""
        stmt = select(UserStudyPlan).where(UserStudyPlan.user_id == user_id)
        return db.scalar(stmt)

    def get_or_create_by_user_id(
        self, db: Session, user_id: int
    ) -> tuple[UserStudyPlan, bool]:
        """Fetch existing study plan or create default (daily_push_count=1)."""
        existing = self.get_by_user_id(db, user_id)
        if existing is not None:
            return existing, False

        plan = UserStudyPlan(
            user_id=user_id,
            daily_push_count=DEFAULT_DAILY_PUSH_COUNT,
            last_batch_date=None,
            last_batch_sent_count=0,
        )
        db.add(plan)
        db.flush()
        return plan, True

    def set_daily_push_count(
        self, db: Session, user_id: int, count: int
    ) -> UserStudyPlan:
        """Update per-user daily push quota."""
        plan, _ = self.get_or_create_by_user_id(db, user_id)
        plan.daily_push_count = count
        db.flush()
        return plan

    def record_batch_item_sent(
        self, db: Session, plan: UserStudyPlan, scheduled_date: date
    ) -> UserStudyPlan:
        """Increment today's sent count on the plan for safe partial-batch resumption."""
        if plan.last_batch_date != scheduled_date:
            plan.last_batch_date = scheduled_date
            plan.last_batch_sent_count = 1
        else:
            plan.last_batch_sent_count += 1
        db.flush()
        return plan
