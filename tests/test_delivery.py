"""Stage 5 tests: Rich daily message, idempotency, retries, timeout safety, and admin APIs."""

import json
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import requests
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.integrations.feishu.client import FeishuClient
from app.integrations.feishu.message_builder import (
    build_daily_poem_card,
    build_daily_poem_fallback_text,
)
from app.models.delivery import DeliveryRecord
from app.models.learning import LearningRecord
from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.services.delivery_service import DeliveryService
from app.services.poem_service import PoemService


class ScriptedSDKClient:
    """Fake lark-oapi client returning scripted responses or raising exceptions."""

    def __init__(self, outcomes: list[Any]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[Any] = []
        self.im = SimpleNamespace(v1=SimpleNamespace(message=self))

    def create(self, request: Any) -> Any:
        self.calls.append(request)
        outcome = self._outcomes.pop(0) if self._outcomes else True
        if isinstance(outcome, Exception):
            raise outcome
        if outcome is True:
            return SimpleNamespace(
                success=lambda: True,
                code=0,
                msg="ok",
                data=SimpleNamespace(message_id=f"om_daily_{len(self.calls)}"),
            )
        return SimpleNamespace(
            success=lambda: False,
            code=50000,
            msg="mock feishu error",
            data=None,
        )


def _seed_poems(db: Session, count: int = 5) -> None:
    poems = json.loads(Path("data/poems.json").read_text(encoding="utf-8"))[:count]
    PoemService().import_poems(db, poems)


def _create_user(
    db: Session,
    open_id: str,
    *,
    push_time: str = "08:00",
    push_enabled: bool = True,
    timezone: str = "Asia/Singapore",
) -> User:
    user, _ = UserRepository().get_or_create_by_open_id(
        db, open_id, timezone=timezone, push_time=push_time
    )
    user.push_enabled = push_enabled
    db.commit()
    db.refresh(user)
    return user


def test_rich_daily_poem_card_and_fallback_contain_all_modules(db_session: Session) -> None:
    """Rich daily card and fallback text must include all 8 modules from KB verbatim."""
    _seed_poems(db_session, count=1)
    poem = PoemService().poem_repo.get_by_sequence_no(db_session, 1)
    assert poem is not None

    card = json.loads(build_daily_poem_card(poem))
    card_dump = json.dumps(card, ensure_ascii=False)
    for expected in (
        "静夜思",
        "李白",
        "床前明月光，",
        "疑是地上霜。",
        "白话译文",
        "重点字词注释",
        "创作背景",
        "常见说法",
        "文学赏析",
        "今日学习建议",
        "试试这样对我说",
    ):
        assert expected in card_dump

    fallback = build_daily_poem_fallback_text(poem)
    assert "床前明月光，" in fallback
    assert "今日学习建议" in fallback
    assert "考考我" in fallback


def test_daily_push_success_and_same_day_idempotency(
    db_session: Session, test_settings: Settings
) -> None:
    """First due trigger pushes poem 1 and advances; duplicate same-day trigger skips."""
    _seed_poems(db_session, count=3)
    user = _create_user(db_session, "ou_daily_1", push_time="08:00")

    sdk = ScriptedSDKClient([True])
    service = DeliveryService(
        feishu_client=FeishuClient(app_id="a", app_secret="b", sdk_client=sdk),
        settings=test_settings,
    )

    sg_8am = datetime(2026, 12, 26, 8, 0, tzinfo=ZoneInfo("Asia/Singapore")).astimezone(
        ZoneInfo("UTC")
    )
    summary1 = service.run_scheduled_scan(db_session, now_utc=sg_8am)
    assert summary1.sent == 1
    assert len(sdk.calls) == 1

    db_session.refresh(user)
    assert user.next_sequence_no == 2
    assert user.current_poem_id == 1

    rec = db_session.scalar(select(DeliveryRecord).where(DeliveryRecord.user_id == user.id))
    assert rec is not None
    assert rec.status == "SUCCESS"
    assert rec.push_time is not None

    learning = db_session.scalar(
        select(LearningRecord).where(
            LearningRecord.user_id == user.id, LearningRecord.poem_id == 1
        )
    )
    assert learning is not None
    assert learning.study_status == "PUSHED"

    # Re-run on the same Singapore day -> strictly skipped, no second send
    sg_9am = datetime(2026, 12, 26, 9, 0, tzinfo=ZoneInfo("Asia/Singapore")).astimezone(
        ZoneInfo("UTC")
    )
    summary2 = service.run_scheduled_scan(db_session, now_utc=sg_9am)
    assert summary2.sent == 0
    assert summary2.skipped == 1
    assert summary2.outcomes[0].reason == "ALREADY_SENT"
    assert len(sdk.calls) == 1
    db_session.refresh(user)
    assert user.next_sequence_no == 2


def test_daily_push_failure_preserves_sequence_and_enforces_retry_limit(
    db_session: Session, test_settings: Settings
) -> None:
    """Failed pushes must not advance next_sequence_no and must stop after max_retries."""
    _seed_poems(db_session, count=2)
    test_settings.daily_push_max_retries = 2
    user = _create_user(db_session, "ou_fail_user", push_time="08:00")

    # Card fails + fallback text fails on each attempt -> 2 calls per attempt
    sdk = ScriptedSDKClient([False, False, False, False, True])
    service = DeliveryService(
        feishu_client=FeishuClient(app_id="a", app_secret="b", sdk_client=sdk),
        settings=test_settings,
    )
    due_time = datetime(2026, 12, 26, 8, 5, tzinfo=ZoneInfo("Asia/Singapore")).astimezone(
        ZoneInfo("UTC")
    )

    s1 = service.run_scheduled_scan(db_session, now_utc=due_time)
    assert s1.failed == 1
    db_session.refresh(user)
    assert user.next_sequence_no == 1

    s2 = service.run_scheduled_scan(db_session, now_utc=due_time)
    assert s2.failed == 1
    db_session.refresh(user)
    assert user.next_sequence_no == 1

    # 3rd attempt exceeds max_retries=2 -> skipped without calling SDK again
    s3 = service.run_scheduled_scan(db_session, now_utc=due_time)
    assert s3.skipped == 1
    assert s3.outcomes[0].reason == "MAX_RETRIES_EXCEEDED"
    assert len(sdk.calls) == 4


def test_daily_push_timeout_marks_uncertain_and_avoids_blind_resend(
    db_session: Session, test_settings: Settings
) -> None:
    """Network timeout must mark UNCERTAIN, skip fallback, and avoid automatic re-send."""
    _seed_poems(db_session, count=2)
    user = _create_user(db_session, "ou_timeout_user", push_time="08:00")

    sdk = ScriptedSDKClient([requests.exceptions.Timeout("read timed out"), True])
    service = DeliveryService(
        feishu_client=FeishuClient(app_id="a", app_secret="b", sdk_client=sdk),
        settings=test_settings,
    )
    due_time = datetime(2026, 12, 26, 8, 0, tzinfo=ZoneInfo("Asia/Singapore")).astimezone(
        ZoneInfo("UTC")
    )

    s1 = service.run_scheduled_scan(db_session, now_utc=due_time)
    assert s1.uncertain == 1
    assert len(sdk.calls) == 1  # No fallback text re-send on timeout

    db_session.refresh(user)
    assert user.next_sequence_no == 1

    rec = db_session.scalar(select(DeliveryRecord).where(DeliveryRecord.user_id == user.id))
    assert rec is not None
    assert rec.status == "UNCERTAIN"

    # Automatic retry / recovery skips UNCERTAIN until operator verifies & forces
    s2 = service.recover_pending_tasks(db_session, now_utc=due_time)
    assert s2.skipped == 1
    assert s2.outcomes[0].reason == "UNCERTAIN_NEEDS_CHECK"
    assert len(sdk.calls) == 1


def test_timezone_not_due_and_startup_recovery_single_poem(
    db_session: Session, test_settings: Settings
) -> None:
    """Users not yet at push_time are skipped; recovery sends at most 1 current poem."""
    _seed_poems(db_session, count=3)
    user_due = _create_user(db_session, "ou_due", push_time="08:00")
    user_later = _create_user(db_session, "ou_later", push_time="09:00")
    user_paused = _create_user(
        db_session, "ou_paused", push_time="08:00", push_enabled=False
    )

    # Simulate a FAILED attempt earlier on the same day for user_due that recovers on restart
    sdk = ScriptedSDKClient([False, False, True])
    service = DeliveryService(
        feishu_client=FeishuClient(app_id="a", app_secret="b", sdk_client=sdk),
        settings=test_settings,
    )

    sg_830 = datetime(2026, 12, 26, 8, 30, tzinfo=ZoneInfo("Asia/Singapore")).astimezone(
        ZoneInfo("UTC")
    )
    first_run = service.run_scheduled_scan(db_session, now_utc=sg_830)
    assert first_run.checked_users == 2  # paused user excluded
    assert first_run.failed == 1
    assert first_run.skipped == 1
    assert first_run.outcomes[1].reason == "NOT_DUE"

    # Startup recovery runs -> retries user_due and succeeds with 1 poem; user_later still NOT_DUE
    recovered = service.recover_pending_tasks(db_session, now_utc=sg_830)
    assert recovered.sent == 1
    assert recovered.skipped == 1

    db_session.refresh(user_due)
    db_session.refresh(user_later)
    db_session.refresh(user_paused)
    assert user_due.next_sequence_no == 2
    assert user_later.next_sequence_no == 1
    assert user_paused.next_sequence_no == 1


def test_admin_push_endpoints_auth_and_behavior(
    client: TestClient, test_settings: Settings
) -> None:
    """Admin push endpoints must require Bearer token and operate cleanly."""
    from app.api.admin import get_delivery_service
    from app.database.connection import get_db

    poems = json.loads(Path("data/poems.json").read_text(encoding="utf-8"))[:3]
    client.post(
        "/api/v1/poems/import",
        json={"poems": poems},
        headers={"Authorization": "Bearer test-admin-token"},
    )

    # Unauthorized calls rejected
    assert client.get("/api/v1/admin/push/status").status_code == 401
    assert (
        client.post(
            "/api/v1/admin/push/test",
            json={"feishu_open_id": "ou_admin_test"},
        ).status_code
        == 401
    )
    assert (
        client.post(
            "/api/v1/admin/push/trigger",
            json={},
            headers={"Authorization": "Bearer wrong-token"},
        ).status_code
        == 401
    )

    sdk = ScriptedSDKClient([True, True])
    stub_delivery = DeliveryService(
        feishu_client=FeishuClient(app_id="a", app_secret="b", sdk_client=sdk),
        settings=test_settings,
    )
    client.app.dependency_overrides[get_delivery_service] = lambda: stub_delivery

    # Create a test user via /poems/today
    client.get("/api/v1/poems/today", headers={"X-User-Open-Id": "ou_admin_user"})

    auth_headers = {"Authorization": "Bearer test-admin-token"}

    # 1. Test push does NOT create delivery_record or advance next_sequence_no
    test_resp = client.post(
        "/api/v1/admin/push/test",
        json={"feishu_open_id": "ou_admin_user", "sequence_no": 2},
        headers=auth_headers,
    )
    assert test_resp.status_code == 200
    assert test_resp.json()["success"] is True
    assert test_resp.json()["sequence_no"] == 2

    today_after_test = client.get(
        "/api/v1/poems/today", headers={"X-User-Open-Id": "ou_admin_user"}
    )
    assert today_after_test.json()["next_sequence_no"] == 1

    # 2. Manual trigger with force=True delivers poem 1 and updates status
    trig_resp = client.post(
        "/api/v1/admin/push/trigger",
        json={"feishu_open_id": "ou_admin_user", "force": True},
        headers=auth_headers,
    )
    assert trig_resp.status_code == 200
    assert trig_resp.json()["sent"] == 1

    status_resp = client.get("/api/v1/admin/push/status", headers=auth_headers)
    assert status_resp.status_code == 200
    assert len(status_resp.json()["recent_deliveries"]) == 1
    assert status_resp.json()["recent_deliveries"][0]["status"] == "SUCCESS"
