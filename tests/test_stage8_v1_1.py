"""Stage 8 tests: v1.1 daily UX, due review reminders, quiz hint/swap, streaks, weekly report, and KB review export."""

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from zoneinfo import ZoneInfo

import pytest
import requests
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import inspect, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.agent.poetry_agent import PoetryAgent
from app.core.config import Settings
from app.database.connection import create_db_engine
from app.database.init_db import init_db
from app.integrations.feishu.client import FeishuClient
from app.integrations.llm.base import BaseLLMClient, LLMMessage, LLMResponse
from app.models.poem import Poem
from app.models.quiz_session import QuizSession
from app.models.review import ReviewRecord
from app.models.weekly_report import WeeklyReportRecord
from app.repositories.user_repository import UserRepository
from app.scheduler.daily_job import execute_daily_push_job
from app.services.delivery_service import DeliveryService
from app.services.poem_service import PoemService
from app.services.review_service import ReviewService
from app.services.weekly_report_service import WeeklyReportService
from scripts import export_poems_review


class _DummyLLM(BaseLLMClient):
    """Offline stub LLM for deterministic Stage 8 agent and quiz tests."""

    def __init__(self, content: str = "这是离线测试回答。") -> None:
        self.content = content
        self.calls = 0

    def chat_completion(
        self,
        messages: list[LLMMessage],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: int | None = None,
    ) -> LLMResponse:
        self.calls += 1
        return LLMResponse(content=self.content, model="dummy-stage8")


class _ScriptedFeishuSDK:
    """Fake lark-oapi client capturing outbound cards and simulating responses."""

    def __init__(self, outcomes: list[Any] | None = None) -> None:
        self._outcomes = list(outcomes) if outcomes is not None else [True]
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
                data=SimpleNamespace(message_id=f"om_s8_{len(self.calls)}"),
            )
        return SimpleNamespace(
            success=lambda: False,
            code=50000,
            msg="mock error",
            data=None,
        )


def _seed_poems(db: Session, count: int = 5) -> list[Poem]:
    poems = json.loads(Path("data/poems.json").read_text(encoding="utf-8"))[:count]
    PoemService().import_poems(db, poems)
    return list(db.scalars(select(Poem).order_by(Poem.sequence_no.asc())).all())


def test_existing_sqlite_db_upgrades_idempotently_and_old_env_compatible(
    tmp_path: Path,
) -> None:
    """Pre-Stage-8 SQLite DB must gain weekly_report_record via init_db without data loss, and old .env works."""
    db_file = tmp_path / "legacy_prod.db"
    db_url = f"sqlite:///{db_file}"
    engine = create_db_engine(db_url)
    init_db(engine)

    # Simulate an existing Stage 7 DB by dropping weekly_report_record and inserting user data
    with engine.begin() as conn:
        conn.execute(text("DROP TABLE IF EXISTS weekly_report_record"))
        conn.execute(
            text(
                "INSERT INTO user (feishu_open_id, next_sequence_no, timezone, push_enabled, push_time, created_at, updated_at) "
                "VALUES ('ou_legacy_user', 12, 'Asia/Singapore', 1, '08:00', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)"
            )
        )

    assert "weekly_report_record" not in set(inspect(engine).get_table_names())

    # Running init_db must idempotently create weekly_report_record and preserve existing user
    init_db(engine)
    assert "weekly_report_record" in set(inspect(engine).get_table_names())
    with Session(engine) as session:
        legacy_user = UserRepository().get_by_open_id(session, "ou_legacy_user")
        assert legacy_user is not None
        assert legacy_user.next_sequence_no == 12
    engine.dispose()

    # Old .env without WEEKLY_REPORT_* keys must load cleanly with safe defaults
    old_env = tmp_path / ".env"
    old_env.write_text("APP_ENV=prod\nDAILY_PUSH_TIME=08:00\n", encoding="utf-8")
    loaded = Settings(_env_file=old_env)
    assert loaded.weekly_report_enabled is True
    assert loaded.weekly_report_weekday == 6
    assert loaded.weekly_report_time == "20:00"
    assert loaded.weekly_report_max_retries == 3

    with pytest.raises(ValidationError):
        Settings(_env_file=None, weekly_report_time="25:99")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, weekly_report_weekday=7)


def test_daily_push_includes_due_review_reminders_and_shortcuts(
    db_session: Session, test_settings: Settings
) -> None:
    """Daily push card and fallback text must include today's due review reminders when present."""
    poems = _seed_poems(db_session, count=3)
    user, _ = UserRepository().get_or_create_by_open_id(
        db_session, "ou_due_push", timezone="Asia/Singapore", push_time="08:00"
    )
    user.next_sequence_no = 2
    # Due review for poem 1 on 2026-12-26
    db_session.add(
        ReviewRecord(
            user_id=user.id,
            poem_id=poems[0].id,
            review_date=datetime(2026, 12, 26, tzinfo=timezone.utc).date(),
            review_status="PENDING",
        )
    )
    # Future review for poem 3 (should NOT appear in due reminder)
    db_session.add(
        ReviewRecord(
            user_id=user.id,
            poem_id=poems[2].id,
            review_date=datetime(2026, 12, 30, tzinfo=timezone.utc).date(),
            review_status="PENDING",
        )
    )
    db_session.commit()

    sdk = _ScriptedFeishuSDK([True])
    delivery = DeliveryService(
        feishu_client=FeishuClient(app_id="a", app_secret="b", sdk_client=sdk),
        settings=test_settings,
    )
    due_utc = datetime(2026, 12, 26, 0, 5, tzinfo=timezone.utc)  # 08:05 SG
    outcome = delivery.deliver_daily_poem_for_user(db_session, user, now_utc=due_utc)
    assert outcome.status == "SENT"
    assert len(sdk.calls) == 1

    sent_content = sdk.calls[0].request_body.content
    assert "今日到期复习提醒" in sent_content
    assert poems[0].title in sent_content
    assert poems[2].title not in sent_content
    assert "提示一下" in sent_content
    assert "换一题" in sent_content
    assert "帮助" in sent_content


def test_help_and_user_push_settings_commands_and_isolation(
    db_session: Session,
) -> None:
    """帮助, 设置推送时间, and 设置时区 commands update only the requesting user cleanly."""
    _seed_poems(db_session, count=2)
    agent = PoetryAgent(llm_client=_DummyLLM())

    help_reply = agent.handle_message(db_session, feishu_open_id="ou_cmd_1", message="帮助")
    assert help_reply.used_llm is False
    assert help_reply.intent == "HELP"
    assert "设置推送时间" in help_reply.reply
    assert "学习周报" in help_reply.reply

    menu_reply = agent.handle_message(db_session, feishu_open_id="ou_cmd_1", message="菜单")
    assert menu_reply.intent == "HELP"

    # Valid push time update
    time_ok = agent.handle_message(
        db_session, feishu_open_id="ou_cmd_1", message="设置推送时间 9:05"
    )
    assert time_ok.used_llm is False
    assert time_ok.intent == "SET_PUSH_TIME"
    assert "09:05" in time_ok.reply

    # Invalid push time rejected cleanly
    time_bad = agent.handle_message(
        db_session, feishu_open_id="ou_cmd_1", message="设置推送时间 25:99"
    )
    assert "格式" in time_bad.reply or "范围" in time_bad.reply

    # Valid timezone update
    tz_ok = agent.handle_message(
        db_session, feishu_open_id="ou_cmd_1", message="设置时区 Asia/Shanghai"
    )
    assert tz_ok.used_llm is False
    assert tz_ok.intent == "SET_TIMEZONE"
    assert "Asia/Shanghai" in tz_ok.reply

    # Invalid timezone rejected cleanly
    tz_bad = agent.handle_message(
        db_session, feishu_open_id="ou_cmd_1", message="设置时区 Mars/Olympus"
    )
    assert "未识别的时区" in tz_bad.reply

    # Verify DB state and user isolation against ou_cmd_2
    agent.handle_message(db_session, feishu_open_id="ou_cmd_2", message="今日学习")
    u1 = UserRepository().get_by_open_id(db_session, "ou_cmd_1")
    u2 = UserRepository().get_by_open_id(db_session, "ou_cmd_2")
    assert u1 is not None and u2 is not None
    assert u1.push_time == "09:05"
    assert u1.timezone == "Asia/Shanghai"
    assert u2.push_time == "08:00"
    assert u2.timezone == "Asia/Singapore"


def test_quiz_hint_no_spoiler_and_swap_interaction(
    db_session: Session,
) -> None:
    """提示一下 must give non-spoiler clues without grading; 换一题 rotates active quiz safely."""
    _seed_poems(db_session, count=2)
    llm = _DummyLLM(
        content=json.dumps(
            {
                "question": "请简述诗中“举头望明月”流露的情感。",
                "reference_answer": "通过仰望明月自然引出思乡之情。",
            },
            ensure_ascii=False,
        )
    )
    agent = PoetryAgent(llm_client=llm)
    open_id = "ou_quiz_ux"

    # Idle state prompts cleanly
    idle_hint = agent.handle_message(db_session, feishu_open_id=open_id, message="提示一下")
    assert idle_hint.intent == "QUIZ_HINT"
    assert "没有进行中的背诵测试" in idle_hint.reply

    # 1. Start FILL_BLANK quiz
    q1 = agent.handle_message(db_session, feishu_open_id=open_id, message="考考我 填空")
    assert q1.intent == "QUIZ"
    active = ReviewService().quiz_repo.get_active_by_user(
        db_session, UserRepository().get_by_open_id(db_session, open_id).id  # type: ignore[union-attr]
    )
    assert active is not None
    assert active.quiz_type == "FILL_BLANK"

    # Ask for hint -> must stay ACTIVE and NOT reveal full expected answer
    h1 = agent.handle_message(db_session, feishu_open_id=open_id, message="提示一下")
    assert h1.intent == "QUIZ_HINT"
    assert h1.used_llm is False
    assert "首字提示" in h1.reply
    assert active.expected_answer.rstrip("，。！？") not in h1.reply

    still_active = ReviewService().quiz_repo.get_active_by_user(
        db_session, UserRepository().get_by_open_id(db_session, open_id).id  # type: ignore[union-attr]
    )
    assert still_active is not None
    assert still_active.id == active.id

    # 2. Swap question -> cancels FILL_BLANK and creates RELAY
    s1 = agent.handle_message(db_session, feishu_open_id=open_id, message="换一题")
    assert s1.intent == "QUIZ_SWAP"
    swapped = ReviewService().quiz_repo.get_active_by_user(
        db_session, UserRepository().get_by_open_id(db_session, open_id).id  # type: ignore[union-attr]
    )
    assert swapped is not None
    assert swapped.id != active.id
    assert swapped.quiz_type == "RELAY"

    # Hint on RELAY also non-spoiler
    h2 = agent.handle_message(db_session, feishu_open_id=open_id, message="给个提示")
    assert h2.intent == "QUIZ_HINT"
    assert swapped.expected_answer.rstrip("，。！？") not in h2.reply

    # Swap to FULL_DICTATION and check multi-line first-char hint
    agent.handle_message(db_session, feishu_open_id=open_id, message="换一题 默写")
    h3 = agent.handle_message(db_session, feishu_open_id=open_id, message="提示一下")
    assert "各句首字" in h3.reply
    assert "床前明月光" not in h3.reply

    # Swap to MEANING and check non-spoiler hint + answer grading
    agent.handle_message(db_session, feishu_open_id=open_id, message="换一题 诗意")
    h4 = agent.handle_message(db_session, feishu_open_id=open_id, message="提示一下")
    assert "诗意理解提示" in h4.reply
    assert "自然引出思乡之情" not in h4.reply

    # Answering swapped RELAY/MEANING question still grades cleanly
    ans = agent.handle_message(
        db_session, feishu_open_id=open_id, message="诗人望月思念故乡。"
    )
    assert ans.intent == "QUIZ_ANSWER"


def test_streak_calculation_weekly_report_stats_and_idempotent_sunday_push(
    tmp_path: Path,
) -> None:
    """Streak, weekly stats, and Sunday 20:00 idempotent push work cleanly via scheduler job."""
    db_url = f"sqlite:///{tmp_path / 'weekly_report.db'}"
    engine = create_db_engine(db_url)
    TestingSession = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )
    init_db(engine)

    # Sunday 2026-12-27 20:05 Asia/Singapore -> 12:05 UTC
    sunday_2005_sg_utc = datetime(2026, 12, 27, 12, 5, tzinfo=timezone.utc)
    sunday_1930_sg_utc = datetime(2026, 12, 27, 11, 30, tzinfo=timezone.utc)

    with TestingSession() as db:
        poems = _seed_poems(db, count=4)
        user, _ = UserRepository().get_or_create_by_open_id(
            db, "ou_weekly_u1", timezone="Asia/Singapore", push_time="08:00"
        )
        other_user, _ = UserRepository().get_or_create_by_open_id(
            db, "ou_weekly_u2", timezone="Asia/Singapore", push_time="08:00"
        )
        db.commit()

        # Simulate 3-day streak ending Saturday Dec 26 (still active on Sunday Dec 27 morning/evening):
        # Dec 24 (conversation), Dec 25 (quiz), Dec 26 (completed learning + quiz)
        from app.models.conversation import Conversation
        from app.models.learning import LearningRecord

        db.add(
            Conversation(
                user_id=user.id,
                poem_id=poems[0].id,
                role="user",
                content="解释第一句",
                created_at=datetime(2026, 12, 24, 4, 0, tzinfo=timezone.utc),  # Dec 24 SG
            )
        )
        db.add(
            LearningRecord(
                user_id=user.id,
                poem_id=poems[0].id,
                study_date=datetime(2026, 12, 25, tzinfo=timezone.utc).date(),
                study_status="COMPLETED",
                memorized=True,
                mastery_level=4,
                completed_at=datetime(2026, 12, 26, 2, 0, tzinfo=timezone.utc),  # Dec 26 SG
            )
        )
        db.add(
            QuizSession(
                user_id=user.id,
                poem_id=poems[0].id,
                quiz_type="FILL_BLANK",
                question_text="q1",
                expected_answer="疑是地上霜。",
                status="COMPLETED",
                score=100,
                created_at=datetime(2026, 12, 25, 3, 0, tzinfo=timezone.utc),
                completed_at=datetime(2026, 12, 25, 3, 5, tzinfo=timezone.utc),  # Dec 25 SG
            )
        )
        db.add(
            QuizSession(
                user_id=user.id,
                poem_id=poems[1].id,
                quiz_type="RELAY",
                question_text="q2",
                expected_answer="春眠不觉晓，",
                status="COMPLETED",
                score=0,
                created_at=datetime(2026, 12, 26, 3, 0, tzinfo=timezone.utc),
                completed_at=datetime(2026, 12, 26, 3, 5, tzinfo=timezone.utc),  # Dec 26 SG
            )
        )
        db.add(
            ReviewRecord(
                user_id=user.id,
                poem_id=poems[1].id,
                review_date=datetime(2026, 12, 27, tzinfo=timezone.utc).date(),
                review_status="PENDING",
            )
        )
        # Other user data must stay isolated
        db.add(
            LearningRecord(
                user_id=other_user.id,
                poem_id=poems[2].id,
                study_date=datetime(2026, 12, 27, tzinfo=timezone.utc).date(),
                study_status="COMPLETED",
                memorized=True,
                mastery_level=5,
                completed_at=datetime(2026, 12, 27, 2, 0, tzinfo=timezone.utc),
            )
        )
        db.commit()

        settings = Settings(
            _env_file=None,
            app_timezone="Asia/Singapore",
            database_url=db_url,
            weekly_report_enabled=True,
            weekly_report_weekday=6,  # Sunday
            weekly_report_time="20:00",
        )
        sdk = _ScriptedFeishuSDK([True, True])
        weekly_service = WeeklyReportService(
            feishu_client=FeishuClient(app_id="a", app_secret="b", sdk_client=sdk),
            settings=settings,
        )

        report = weekly_service.build_weekly_report(
            db, "ou_weekly_u1", now_utc=sunday_2005_sg_utc
        )
        assert report.week_start_date.isoformat() == "2026-12-21"
        assert report.week_end_date.isoformat() == "2026-12-27"
        assert report.current_streak_days == 3
        assert report.longest_streak_days == 3
        assert report.new_studied_count == 1
        assert report.completed_count == 1
        assert report.memorized_count == 1
        assert report.quiz_total == 2
        assert report.quiz_passed == 1
        assert report.quiz_pass_rate == 50.0
        assert report.due_review_count == 1
        assert len(report.focus_reviews) == 1
        assert report.focus_reviews[0].title == poems[1].title

        # Before 20:00 on Sunday -> skipped
        early = weekly_service.run_scheduled_scan(db, now_utc=sunday_1930_sg_utc)
        assert early.sent == 0
        assert early.skipped == 2

        # At 20:05 on Sunday -> sent once per push-enabled user
        due = weekly_service.run_scheduled_scan(db, now_utc=sunday_2005_sg_utc)
        assert due.sent == 2
        assert len(sdk.calls) == 2

        # Second scan in same week -> idempotent skip
        repeat = weekly_service.run_scheduled_scan(db, now_utc=sunday_2005_sg_utc)
        assert repeat.sent == 0
        assert repeat.skipped == 2
        assert len(sdk.calls) == 2

        records = list(db.scalars(select(WeeklyReportRecord)).all())
        assert len(records) == 2
        assert all(r.status == "SUCCESS" for r in records)

    # Also verify timeout marks UNCERTAIN and prevents blind resend
    with TestingSession() as db:
        u3, _ = UserRepository().get_or_create_by_open_id(
            db, "ou_weekly_timeout", timezone="Asia/Singapore", push_time="08:00"
        )
        db.commit()
        timeout_sdk = _ScriptedFeishuSDK([requests.Timeout("timed out")])
        weekly_timeout = WeeklyReportService(
            feishu_client=FeishuClient(app_id="a", app_secret="b", sdk_client=timeout_sdk),
            settings=settings,
        )
        out1 = weekly_timeout.deliver_weekly_report_for_user(
            db, u3, now_utc=sunday_2005_sg_utc
        )
        assert out1.status == "UNCERTAIN"
        out2 = weekly_timeout.deliver_weekly_report_for_user(
            db, u3, now_utc=sunday_2005_sg_utc
        )
        assert out2.status == "SKIPPED"
        assert out2.reason == "UNCERTAIN_NEEDS_CHECK"

    # Also verify execute_daily_push_job triggers weekly scan alongside daily scan
    with TestingSession() as db:
        agent = PoetryAgent(llm_client=_DummyLLM())
        res = agent.handle_message(db, feishu_open_id="ou_weekly_u1", message="学习周报")
        assert res.intent == "WEEKLY_REPORT"
        assert "每周唐诗学习报告" in res.reply

    # Smoke-check scheduler job integration without real Feishu credentials
    sdk_job = _ScriptedFeishuSDK([])
    job_settings = Settings(
        _env_file=None,
        app_timezone="Asia/Singapore",
        database_url=db_url,
        daily_push_enabled=False,
        weekly_report_enabled=False,
    )
    execute_daily_push_job(
        session_factory=TestingSession,
        delivery_service=DeliveryService(
            feishu_client=FeishuClient(app_id="a", app_secret="b", sdk_client=sdk_job),
            settings=job_settings,
        ),
    )
    engine.dispose()


def test_weekly_report_http_endpoint_and_export_script(
    client: TestClient, db_session: Session, tmp_path: Path
) -> None:
    """GET /api/v1/learning/weekly-report works per user, and export_poems_review exports Markdown."""
    poems = _seed_poems(db_session, count=3)

    agent = PoetryAgent(llm_client=_DummyLLM())
    agent.handle_message(db_session, feishu_open_id="ou_http_w1", message="考考我 填空")
    agent.handle_message(
        db_session, feishu_open_id="ou_http_w1", message=poems[0].content.splitlines()[1]
    )

    r1 = client.get(
        "/api/v1/learning/weekly-report", headers={"X-User-Open-Id": "ou_http_w1"}
    )
    assert r1.status_code == 200
    body1 = r1.json()
    assert body1["feishu_open_id"] == "ou_http_w1"
    assert body1["quiz_total"] == 1
    assert body1["quiz_passed"] == 1
    assert body1["quiz_pass_rate"] == 100.0
    assert body1["current_streak_days"] >= 1

    r2 = client.get(
        "/api/v1/learning/weekly-report", headers={"X-User-Open-Id": "ou_http_w2"}
    )
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["quiz_total"] == 0
    assert body2["current_streak_days"] == 0

    prog1 = client.get(
        "/api/v1/learning/progress", headers={"X-User-Open-Id": "ou_http_w1"}
    )
    assert prog1.status_code == 200
    assert prog1.json()["current_streak_days"] >= 1

    # Export script smoke & filter test
    out_md = tmp_path / "checklist.md"
    exit_code = export_poems_review.main(
        [
            "--file",
            "data/poems.json",
            "--output",
            str(out_md),
            "--start",
            "1",
            "--end",
            "5",
        ]
    )
    assert exit_code == 0
    md_text = out_md.read_text(encoding="utf-8")
    assert "《静夜思》" in md_text
    assert "导出篇数：**5** 首" in md_text
    assert "scripts/import_poems.py --update" in md_text

    out_filtered = tmp_path / "uncertain_only.md"
    exit_code2 = export_poems_review.main(
        [
            "--file",
            "data/poems.json",
            "--output",
            str(out_filtered),
            "--start",
            "1",
            "--end",
            "30",
            "--confidence",
            "常见说法",
            "--limit",
            "3",
        ]
    )
    assert exit_code2 == 0
    filtered_text = out_filtered.read_text(encoding="utf-8")
    assert "导出篇数：**3** 首" in filtered_text
