"""Tests for customizable study plan, daily push quota (1-5), and manual progress advance."""

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session

from app.agent.poetry_agent import PoetryAgent
from app.core.config import Settings
from app.database.connection import create_db_engine
from app.database.init_db import init_db
from app.integrations.feishu.client import FeishuClient
from app.integrations.llm.base import BaseLLMClient, LLMMessage, LLMResponse
from app.models.learning import LearningRecord
from app.models.poem import Poem
from app.models.review import ReviewRecord
from app.repositories.user_repository import UserRepository
from app.services.delivery_service import DeliveryService
from app.services.poem_service import PoemService


class _StubLLM(BaseLLMClient):
    def chat_completion(
        self,
        messages: list[LLMMessage],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: int | None = None,
    ) -> LLMResponse:
        return LLMResponse(content="ok", model="stub")


class _ScriptedFeishuSDK:
    def __init__(self, outcomes: list[Any]) -> None:
        self._outcomes = list(outcomes)
        self.calls: list[Any] = []
        self.im = SimpleNamespace(v1=SimpleNamespace(message=self))

    def create(self, request: Any) -> Any:
        self.calls.append(request)
        outcome = self._outcomes.pop(0) if self._outcomes else True
        if outcome is True:
            return SimpleNamespace(
                success=lambda: True,
                code=0,
                msg="ok",
                data=SimpleNamespace(message_id=f"om_plan_{len(self.calls)}"),
            )
        return SimpleNamespace(
            success=lambda: False,
            code=50000,
            msg="mock error",
            data=None,
        )


def _seed_poems(db: Session, count: int = 10) -> list[Poem]:
    poems = json.loads(Path("data/poems.json").read_text(encoding="utf-8"))[:count]
    PoemService().import_poems(db, poems)
    return list(db.scalars(select(Poem).order_by(Poem.sequence_no.asc())).all())


def test_user_study_plan_table_migrates_idempotently(tmp_path: Path) -> None:
    """Pre-existing SQLite DB gains user_study_plan via init_db without data loss."""
    db_url = f"sqlite:///{tmp_path / 'legacy_plan.db'}"
    engine = create_db_engine(db_url)
    init_db(engine)

    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS user_study_plan"))
        conn.execute(
            text(
                "INSERT INTO user (feishu_open_id, next_sequence_no, timezone, push_enabled, push_time, created_at, updated_at) "
                "VALUES ('ou_plan_legacy', 8, 'Asia/Singapore', 1, '08:00', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )

    assert "user_study_plan" not in set(inspect(engine).get_table_names())
    init_db(engine)
    assert "user_study_plan" in set(inspect(engine).get_table_names())
    with Session(engine) as session:
        user = UserRepository().get_by_open_id(session, "ou_plan_legacy")
        assert user is not None and user.next_sequence_no == 8
    engine.dispose()


def test_feishu_study_plan_and_advance_commands_with_isolation(
    db_session: Session,
) -> None:
    """Users can set daily push count, skip familiar poems, jump to poem/seq, and stay isolated."""
    poems = _seed_poems(db_session, count=10)
    agent = PoetryAgent(llm_client=_StubLLM())
    u1 = "ou_plan_u1"
    u2 = "ou_plan_u2"

    # Initial plan
    p1 = agent.handle_message(db_session, feishu_open_id=u1, message="我的学习计划")
    assert p1.intent == "VIEW_STUDY_PLAN"
    assert "每天 1 首" in p1.reply

    # Set daily push count (digit & Chinese numeral & validation)
    set2 = agent.handle_message(db_session, feishu_open_id=u1, message="设置每天推送 3 首")
    assert set2.intent == "SET_DAILY_PUSH_COUNT"
    assert "每天 3 首" in set2.reply

    set_cn = agent.handle_message(db_session, feishu_open_id=u1, message="每天推送两首")
    assert set_cn.intent == "SET_DAILY_PUSH_COUNT"
    assert "每天 2 首" in set_cn.reply

    bad_cnt = agent.handle_message(db_session, feishu_open_id=u1, message="设置每天推送 9 首")
    assert "1～5 首" in bad_cnt.reply

    # Preview command still must NOT advance next_sequence_no
    agent.handle_message(db_session, feishu_open_id=u1, message="今日学习")
    user1 = UserRepository().get_by_open_id(db_session, u1)
    assert user1 is not None
    seq_before_preview = user1.next_sequence_no
    agent.handle_message(db_session, feishu_open_id=u1, message="下一首")
    db_session.refresh(user1)
    assert user1.next_sequence_no == seq_before_preview

    # 跳过这首 marks current poem mastered (5/5) and moves to poem 2
    skip_one = agent.handle_message(db_session, feishu_open_id=u1, message="跳过这首")
    assert skip_one.intent == "ADVANCE_PROGRESS"
    assert "已掌握" in skip_one.reply
    assert poems[1].title in skip_one.reply
    db_session.refresh(user1)
    assert user1.current_poem_id == poems[1].id
    assert user1.next_sequence_no == 3
    lr1 = db_session.scalar(
        select(LearningRecord).where(
            LearningRecord.user_id == user1.id, LearningRecord.poem_id == poems[0].id
        )
    )
    assert lr1 is not None and lr1.memorized is True and lr1.mastery_level == 5

    # 再来一首 advances 1 poem without marking current as mastered
    next_now = agent.handle_message(db_session, feishu_open_id=u1, message="再来一首")
    assert next_now.intent == "ADVANCE_PROGRESS"
    assert poems[2].title in next_now.reply
    db_session.refresh(user1)
    assert user1.current_poem_id == poems[2].id
    assert user1.next_sequence_no == 4

    # 跳过 2 首 jumps from poem 3 -> poem 5
    skip_two = agent.handle_message(db_session, feishu_open_id=u1, message="跳过 2 首")
    assert poems[4].title in skip_two.reply
    db_session.refresh(user1)
    assert user1.current_poem_id == poems[4].id
    assert user1.next_sequence_no == 6

    # 跳到第 8 首
    jump_seq = agent.handle_message(db_session, feishu_open_id=u1, message="跳到第 8 首")
    assert poems[7].title in jump_seq.reply
    db_session.refresh(user1)
    assert user1.current_poem_id == poems[7].id
    assert user1.next_sequence_no == 9

    # 从《诗名》开始
    jump_title = agent.handle_message(
        db_session, feishu_open_id=u1, message=f"从《{poems[3].title}》开始"
    )
    assert poems[3].title in jump_title.reply
    db_session.refresh(user1)
    assert user1.current_poem_id == poems[3].id
    assert user1.next_sequence_no == 5

    # Jumping past end caps gracefully
    past_end = agent.handle_message(db_session, feishu_open_id=u1, message="跳过 50 首")
    assert "题库末尾" in past_end.reply
    db_session.refresh(user1)
    assert user1.next_sequence_no == 11

    # User 2 stays completely isolated
    p2 = agent.handle_message(db_session, feishu_open_id=u2, message="我的学习计划")
    assert "每天 1 首" in p2.reply
    assert "第 1 首" in p2.reply


def test_multi_poem_daily_push_and_partial_retry_resumption(
    db_session: Session, test_settings: Settings
) -> None:
    """When daily_push_count=3, delivery pushes 3 poems idempotently and resumes cleanly on failure."""
    poems = _seed_poems(db_session, count=8)
    agent = PoetryAgent(llm_client=_StubLLM())
    agent.handle_message(db_session, feishu_open_id="ou_batch_ok", message="设置每天推送 3 首")
    user_ok = UserRepository().get_by_open_id(db_session, "ou_batch_ok")
    assert user_ok is not None

    # Seed one due review so we verify due reminder only attaches once to first card
    db_session.add(
        ReviewRecord(
            user_id=user_ok.id,
            poem_id=poems[7].id,
            review_date=datetime(2026, 12, 29, tzinfo=timezone.utc).date(),
            review_status="PENDING",
        )
    )
    db_session.commit()

    sdk_ok = _ScriptedFeishuSDK([True, True, True])
    delivery_ok = DeliveryService(
        feishu_client=FeishuClient(app_id="a", app_secret="b", sdk_client=sdk_ok),
        settings=test_settings,
    )
    due_utc = datetime(2026, 12, 29, 0, 5, tzinfo=timezone.utc)

    out1 = delivery_ok.deliver_daily_poem_for_user(db_session, user_ok, now_utc=due_utc)
    assert out1.status == "SENT"
    assert out1.sequence_no == 3
    assert len(sdk_ok.calls) == 3
    assert "今日到期复习提醒" in sdk_ok.calls[0].request_body.content
    assert "今日到期复习提醒" not in sdk_ok.calls[1].request_body.content
    db_session.refresh(user_ok)
    assert user_ok.next_sequence_no == 4
    assert user_ok.current_poem_id == poems[2].id

    # Same-day repeat is idempotent
    out_repeat = delivery_ok.deliver_daily_poem_for_user(db_session, user_ok, now_utc=due_utc)
    assert out_repeat.status == "SKIPPED"
    assert out_repeat.reason == "ALREADY_SENT"
    assert len(sdk_ok.calls) == 3

    # Partial failure resumption: poem 1 succeeds, poem 2 fails (card + fallback) -> retry sends only poems 2 and 3
    agent.handle_message(db_session, feishu_open_id="ou_batch_retry", message="设置每天推送 3 首")
    user_retry = UserRepository().get_by_open_id(db_session, "ou_batch_retry")
    assert user_retry is not None

    sdk_retry = _ScriptedFeishuSDK([True, False, False, True, True])
    delivery_retry = DeliveryService(
        feishu_client=FeishuClient(app_id="a", app_secret="b", sdk_client=sdk_retry),
        settings=test_settings,
    )
    fail_out = delivery_retry.deliver_daily_poem_for_user(
        db_session, user_retry, now_utc=due_utc
    )
    assert fail_out.status == "FAILED"
    db_session.refresh(user_retry)
    assert user_retry.next_sequence_no == 2  # poem 1 already sent & saved

    resume_out = delivery_retry.deliver_daily_poem_for_user(
        db_session, user_retry, now_utc=due_utc
    )
    assert resume_out.status == "SENT"
    assert resume_out.sequence_no == 3
    assert len(sdk_retry.calls) == 5  # 1 (ok) + 2 (card+fallback fail) + 2 (remaining)
    db_session.refresh(user_retry)
    assert user_retry.next_sequence_no == 4


def test_study_plan_and_advance_http_endpoints(
    client: TestClient, db_session: Session
) -> None:
    """HTTP GET/POST /learning/plan and POST /learning/advance work with per-user isolation."""
    _seed_poems(db_session, count=6)
    h1 = {"X-User-Open-Id": "ou_http_plan1"}
    h2 = {"X-User-Open-Id": "ou_http_plan2"}

    get_resp = client.get("/api/v1/learning/plan", headers=h1)
    assert get_resp.status_code == 200
    assert get_resp.json()["daily_push_count"] == 1
    assert get_resp.json()["remaining_poems"] == 6
    assert get_resp.json()["estimated_days_remaining"] == 6

    upd_resp = client.post(
        "/api/v1/learning/plan",
        json={"daily_push_count": 2, "push_time": "07:30"},
        headers=h1,
    )
    assert upd_resp.status_code == 200
    assert upd_resp.json()["daily_push_count"] == 2
    assert upd_resp.json()["push_time"] == "07:30"
    assert upd_resp.json()["estimated_days_remaining"] == 3

    adv_resp = client.post(
        "/api/v1/learning/advance",
        json={"target_sequence_no": 4, "mark_current_mastered": True},
        headers=h1,
    )
    assert adv_resp.status_code == 200
    assert adv_resp.json()["current_poem_sequence_no"] == 4
    assert adv_resp.json()["next_sequence_no"] == 5

    # User 2 stays isolated
    get_u2 = client.get("/api/v1/learning/plan", headers=h2)
    assert get_u2.status_code == 200
    assert get_u2.json()["daily_push_count"] == 1
    assert get_u2.json()["next_sequence_no"] == 1
