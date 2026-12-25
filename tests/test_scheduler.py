"""Stage 5 tests: APScheduler singleton lock, job registration, and scheduled execution."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.database.connection import create_db_engine
from app.database.init_db import init_db
from app.integrations.feishu.client import FeishuClient
from app.repositories.user_repository import UserRepository
from app.scheduler.daily_job import execute_daily_push_job
from app.scheduler.scheduler import DailyPushScheduler
from app.services.delivery_service import DeliveryService
from app.services.poem_service import PoemService


class _StubSDK:
    def __init__(self) -> None:
        self.sent = 0
        self.im = SimpleNamespace(v1=SimpleNamespace(message=self))

    def create(self, _: Any) -> Any:
        self.sent += 1
        return SimpleNamespace(
            success=lambda: True,
            code=0,
            msg="ok",
            data=SimpleNamespace(message_id=f"om_sched_{self.sent}"),
        )


def test_scheduler_singleton_lock_and_no_duplicate_jobs(tmp_path: Path) -> None:
    """Only one scheduler instance can hold the lock; repeated start must not duplicate jobs."""
    db_url = f"sqlite:///{tmp_path / 'sched_lock.db'}"
    engine = create_db_engine(db_url)
    TestingSession = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )
    init_db(engine)

    settings = Settings(
        _env_file=None,
        app_timezone="Asia/Singapore",
        database_url=db_url,
        scheduler_enabled=True,
        daily_push_enabled=True,
        scheduler_lock_file=str(tmp_path / "scheduler.lock"),
    )

    sched1 = DailyPushScheduler(settings=settings, session_factory=TestingSession)
    sched2 = DailyPushScheduler(settings=settings, session_factory=TestingSession)

    assert sched1.start(run_recovery=False) is True
    # Repeated start on same instance keeps exactly 1 scan job
    assert sched1.start(run_recovery=False) is True
    status1 = sched1.get_status()
    assert status1["running"] is True
    assert status1["lock_acquired"] is True
    assert status1["timezone"] == "Asia/Singapore"
    assert len(status1["jobs"]) == 1

    # Second instance blocked by exclusive file lock
    assert sched2.start(run_recovery=False) is False

    # After first stops, second can acquire lock cleanly
    sched1.stop()
    assert sched2.start(run_recovery=False) is True
    sched2.stop()
    engine.dispose()


def test_scheduled_job_executes_at_configured_push_time(tmp_path: Path) -> None:
    """Simulate setting user push_time near current SG time and running execute_daily_push_job."""
    db_url = f"sqlite:///{tmp_path / 'sched_run.db'}"
    engine = create_db_engine(db_url)
    TestingSession = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )
    init_db(engine)

    now_sg = datetime.now(ZoneInfo("Asia/Singapore"))
    due_hhmm = (now_sg - timedelta(minutes=1)).strftime("%H:%M")

    with TestingSession() as db:
        poems = json.loads(Path("data/poems.json").read_text(encoding="utf-8"))[:2]
        PoemService().import_poems(db, poems)
        user, _ = UserRepository().get_or_create_by_open_id(
            db, "ou_sched_user", timezone="Asia/Singapore", push_time=due_hhmm
        )
        db.commit()
        user_id = user.id

    sdk = _StubSDK()
    settings = Settings(
        _env_file=None,
        app_timezone="Asia/Singapore",
        database_url=db_url,
        daily_push_enabled=True,
        scheduler_enabled=True,
        scheduler_lock_file=str(tmp_path / "run.lock"),
    )
    delivery_service = DeliveryService(
        feishu_client=FeishuClient(app_id="a", app_secret="b", sdk_client=sdk),
        settings=settings,
    )

    summary = execute_daily_push_job(
        session_factory=TestingSession, delivery_service=delivery_service
    )
    assert summary.sent == 1
    assert sdk.sent == 1

    # Second tick in the same day must be idempotent
    summary2 = execute_daily_push_job(
        session_factory=TestingSession, delivery_service=delivery_service
    )
    assert summary2.sent == 0
    assert summary2.skipped == 1
    assert sdk.sent == 1

    with TestingSession() as db:
        refreshed = UserRepository().get_by_id(db, user_id)
        assert refreshed is not None
        assert refreshed.next_sequence_no == 2

    engine.dispose()
