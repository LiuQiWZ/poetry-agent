"""Stage 6 tests: 4-mode recitation quizzes, restart persistence, spaced reviews, and learning APIs."""

import json
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient
from sqlalchemy import inspect, select
from sqlalchemy.orm import Session, sessionmaker

from app.agent.poetry_agent import PoetryAgent
from app.core.config import Settings
from app.database.connection import create_db_engine
from app.database.init_db import init_db
from app.integrations.llm.base import BaseLLMClient, LLMClientError, LLMMessage, LLMResponse
from app.models.learning import LearningRecord
from app.models.quiz_session import QuizSession
from app.models.review import ReviewRecord
from app.repositories.user_repository import UserRepository
from app.services.poem_service import PoemService
from app.services.review_service import ReviewService


class ScriptedQuizLLM(BaseLLMClient):
    """Stub LLM supporting scripted responses or error fallback for MEANING quizzes."""

    def __init__(self, responses: list[LLMResponse | Exception]) -> None:
        self._responses = list(responses)

    def chat_completion(
        self,
        messages: list[LLMMessage],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: int | None = None,
    ) -> LLMResponse:
        item = self._responses.pop(0) if self._responses else LLMResponse(content="{}")
        if isinstance(item, Exception):
            raise item
        return item


def _seed_poems(db: Session, count: int = 5) -> None:
    poems = json.loads(Path("data/poems.json").read_text(encoding="utf-8"))[:count]
    PoemService().import_poems(db, poems)


def test_quiz_session_table_created(db_session: Session) -> None:
    """init_db should create quiz_session alongside the 7 core tables."""
    tables = set(inspect(db_session.bind).get_table_names())
    assert "quiz_session" in tables


def test_four_recitation_modes_and_grading(
    db_session: Session, test_settings: Settings
) -> None:
    """All 4 quiz modes (FILL_BLANK, RELAY, FULL_DICTATION, MEANING) should grade accurately."""
    _seed_poems(db_session, count=3)
    llm = ScriptedQuizLLM(
        [
            LLMResponse(
                content=json.dumps(
                    {
                        "question": "诗句“疑是地上霜”中的“疑”表达了诗人怎样的感受？",
                        "reference_answer": "表达诗人在半梦半醒间把皎洁月光错认作白霜的恍惚感。",
                    },
                    ensure_ascii=False,
                )
            ),
            LLMResponse(
                content=json.dumps(
                    {
                        "score": 90,
                        "is_correct": True,
                        "feedback": "准确抓住了错认月光为白霜的视觉感受。",
                    },
                    ensure_ascii=False,
                )
            ),
        ]
    )
    service = ReviewService(llm_client=llm, settings=test_settings)
    open_id = "ou_four_modes"

    # 1. FILL_BLANK (punctuation-insensitive exact match)
    q1 = service.start_quiz(db_session, feishu_open_id=open_id, quiz_type="FILL_BLANK")
    assert q1.quiz_type == "FILL_BLANK"
    assert "第2句：________" in q1.question_text
    assert "疑是地上霜" not in q1.question_text  # answer not leaked
    g1 = service.submit_quiz_answer(db_session, feishu_open_id=open_id, answer="疑是地上霜")
    assert g1.is_correct is True
    assert g1.score == 100

    # 2. RELAY (wrong answer points out error and shows canonical line)
    q2 = service.start_quiz(db_session, feishu_open_id=open_id, quiz_type="RELAY")
    assert q2.quiz_type == "RELAY"
    g2 = service.submit_quiz_answer(db_session, feishu_open_id=open_id, answer="低头思故乡")
    assert g2.is_correct is False
    assert g2.score == 0
    assert "正确答案" in g2.feedback
    assert q2.expected_answer in g2.feedback

    # 3. FULL_DICTATION (partial match reports missing lines; exact passes)
    q3 = service.start_quiz(db_session, feishu_open_id=open_id, quiz_type="FULL_DICTATION")
    assert q3.quiz_type == "FULL_DICTATION"
    g3 = service.submit_quiz_answer(
        db_session,
        feishu_open_id=open_id,
        answer="床前明月光，疑是地上霜。举头望明月，低头思故乡。",
    )
    assert g3.is_correct is True
    assert g3.score == 100

    # 4. MEANING (LLM semantic question + grading)
    q4 = service.start_quiz(db_session, feishu_open_id=open_id, quiz_type="MEANING")
    assert q4.quiz_type == "MEANING"
    g4 = service.submit_quiz_answer(
        db_session,
        feishu_open_id=open_id,
        answer="诗人刚醒时恍惚把明亮月光当成了地上的白霜。",
    )
    assert g4.is_correct is True
    assert g4.score == 90


def test_meaning_quiz_offline_fallback(
    db_session: Session, test_settings: Settings
) -> None:
    """MEANING quiz should fall back cleanly to KB annotations if LLM errors."""
    _seed_poems(db_session, count=1)
    failing_llm = ScriptedQuizLLM(
        [LLMClientError("offline"), LLMClientError("offline")]
    )
    service = ReviewService(llm_client=failing_llm, settings=test_settings)
    q = service.start_quiz(db_session, feishu_open_id="ou_fallback", quiz_type="MEANING")
    assert "诗意理解题" in q.question_text
    res = service.submit_quiz_answer(
        db_session, feishu_open_id="ou_fallback", answer=q.expected_answer
    )
    assert res.is_correct is True


def test_quiz_state_persists_across_service_restart(tmp_path: Path) -> None:
    """An active quiz created before restart must be graded properly after restart."""
    db_url = f"sqlite:///{tmp_path / 'restart_quiz.db'}"
    engine1 = create_db_engine(db_url)
    Session1 = sessionmaker(
        bind=engine1, autocommit=False, autoflush=False, expire_on_commit=False
    )
    init_db(engine1)

    with Session1() as db:
        _seed_poems(db, count=2)
        agent1 = PoetryAgent(llm_client=ScriptedQuizLLM([]))
        q_reply = agent1.handle_message(
            db, feishu_open_id="ou_restart", message="考考我 填空"
        )
        assert q_reply.intent == "QUIZ"
        assert "________" in q_reply.reply
    engine1.dispose()

    # Simulate process restart with new engine, sessionmaker, and PoetryAgent instance
    engine2 = create_db_engine(db_url)
    Session2 = sessionmaker(
        bind=engine2, autocommit=False, autoflush=False, expire_on_commit=False
    )
    init_db(engine2)
    with Session2() as db:
        agent2 = PoetryAgent(llm_client=ScriptedQuizLLM([]))
        a_reply = agent2.handle_message(
            db, feishu_open_id="ou_restart", message="疑是地上霜"
        )
        assert a_reply.intent == "QUIZ_ANSWER"
        assert "回答完全正确" in a_reply.reply

        # Verify quiz session, learning_record, and review_record persisted in DB
        user = UserRepository().get_by_open_id(db, "ou_restart")
        assert user is not None
        qs = db.scalar(select(QuizSession).where(QuizSession.user_id == user.id))
        assert qs is not None and qs.status == "COMPLETED" and qs.score == 100
        lr = db.scalar(select(LearningRecord).where(LearningRecord.user_id == user.id))
        assert lr is not None and lr.memorized is True and lr.mastery_level >= 2
        rr = db.scalar(select(ReviewRecord).where(ReviewRecord.user_id == user.id))
        assert rr is not None and rr.review_status == "PENDING"
    engine2.dispose()


def test_spaced_repetition_intervals_and_wrong_shortening(db_session: Session) -> None:
    """Correct answers advance 1->3->7->15 days; wrong answers shorten back to configured minimum."""
    _seed_poems(db_session, count=1)
    custom_settings = Settings(
        _env_file=None,
        review_intervals_days=(1, 3, 7, 15),
        review_wrong_interval_days=1,
    )
    service = ReviewService(llm_client=ScriptedQuizLLM([]), settings=custom_settings)
    user, _ = UserRepository().get_or_create_by_open_id(db_session, "ou_spaced")
    db_session.commit()

    base_utc = datetime(2026, 12, 26, 1, 0, tzinfo=ZoneInfo("UTC"))
    today_sg = base_utc.astimezone(ZoneInfo("Asia/Singapore")).date()

    # Initial pass -> +1 day
    d1 = service.schedule_next_review(
        db_session, user=user, poem_id=1, is_correct=True, now_utc=base_utc
    )
    assert d1 == today_sg + timedelta(days=1)

    # 1st review pass -> +3 days
    d2 = service.schedule_next_review(
        db_session, user=user, poem_id=1, is_correct=True, now_utc=base_utc
    )
    assert d2 == today_sg + timedelta(days=3)

    # 2nd review pass -> +7 days
    d3 = service.schedule_next_review(
        db_session, user=user, poem_id=1, is_correct=True, now_utc=base_utc
    )
    assert d3 == today_sg + timedelta(days=7)

    # 3rd review pass -> +15 days
    d4 = service.schedule_next_review(
        db_session, user=user, poem_id=1, is_correct=True, now_utc=base_utc
    )
    assert d4 == today_sg + timedelta(days=15)

    # Wrong answer shortens interval back to 1 day
    d_wrong = service.schedule_next_review(
        db_session, user=user, poem_id=1, is_correct=False, now_utc=base_utc
    )
    assert d_wrong == today_sg + timedelta(days=1)


def test_stage6_feishu_commands_and_user_isolation(db_session: Session) -> None:
    """Commands 今日背诵/退出测试/我的进度/复习列表/切换诗词 must work and isolate users."""
    _seed_poems(db_session, count=5)
    agent = PoetryAgent(llm_client=ScriptedQuizLLM([]))

    # User A starts 今日背诵, answers correctly, checks 我的进度 & 复习列表
    r_quiz = agent.handle_message(db_session, feishu_open_id="ou_u1", message="今日背诵 填空")
    assert r_quiz.intent == "TODAY_QUIZ"
    assert "静夜思" in r_quiz.reply

    r_ans = agent.handle_message(db_session, feishu_open_id="ou_u1", message="疑是地上霜")
    assert "回答完全正确" in r_ans.reply

    r_prog = agent.handle_message(db_session, feishu_open_id="ou_u1", message="我的进度")
    assert "已背诵：1 首" in r_prog.reply
    assert "待复习：1 首" in r_prog.reply

    r_rev = agent.handle_message(db_session, feishu_open_id="ou_u1", message="复习列表")
    assert "《静夜思》" in r_rev.reply

    # Switching poem cancels any active quiz for User A
    agent.handle_message(db_session, feishu_open_id="ou_u1", message="考考我 接龙")
    assert (
        agent.review_service.quiz_repo.get_active_by_user(
            db_session, UserRepository().get_by_open_id(db_session, "ou_u1").id
        )
        is not None
    )
    agent.handle_message(db_session, feishu_open_id="ou_u1", message="切换到《春晓》")
    assert (
        agent.review_service.quiz_repo.get_active_by_user(
            db_session, UserRepository().get_by_open_id(db_session, "ou_u1").id
        )
        is None
    )

    # Cancel command works cleanly
    agent.handle_message(db_session, feishu_open_id="ou_u1", message="考考我 默写")
    r_cancel = agent.handle_message(db_session, feishu_open_id="ou_u1", message="退出测试")
    assert "已退出当前背诵测试" in r_cancel.reply

    # User B remains isolated with 0 studied / 0 reviews
    r_prog_b = agent.handle_message(db_session, feishu_open_id="ou_u2", message="我的进度")
    assert "已学习/接触：0 首" in r_prog_b.reply
    assert "待复习：0 首" in r_prog_b.reply


def test_learning_http_endpoints_and_isolation(client: TestClient) -> None:
    """Learning statistics, history, reviews, start, complete, and memorize APIs should work."""
    poems = json.loads(Path("data/poems.json").read_text(encoding="utf-8"))[:3]
    client.post(
        "/api/v1/poems/import",
        json={"poems": poems},
        headers={"Authorization": "Bearer test-admin-token"},
    )

    headers_a = {"X-User-Open-Id": "ou_learn_a"}
    headers_b = {"X-User-Open-Id": "ou_learn_b"}

    start_resp = client.post("/api/v1/learning/start", json={"poem_id": 1}, headers=headers_a)
    assert start_resp.status_code == 200
    assert start_resp.json()["study_status"] == "LEARNING"

    complete_resp = client.post(
        "/api/v1/learning/complete", json={"poem_id": 1}, headers=headers_a
    )
    assert complete_resp.status_code == 200
    assert complete_resp.json()["study_status"] == "COMPLETED"

    mem_resp = client.post(
        "/api/v1/learning/memorize",
        json={"poem_id": 1, "memorized": True, "mastery_level": 5},
        headers=headers_a,
    )
    assert mem_resp.status_code == 200
    assert mem_resp.json()["memorized"] is True
    assert mem_resp.json()["mastery_level"] == 5

    prog_a = client.get("/api/v1/learning/progress", headers=headers_a)
    assert prog_a.status_code == 200
    assert prog_a.json()["studied_count"] == 1
    assert prog_a.json()["memorized_count"] == 1
    assert prog_a.json()["pending_review_count"] == 1

    hist_a = client.get("/api/v1/learning/history", headers=headers_a)
    assert hist_a.status_code == 200
    assert hist_a.json()["total"] == 1
    assert hist_a.json()["items"][0]["title"] == "静夜思"

    rev_a = client.get("/api/v1/learning/reviews", headers=headers_a)
    assert rev_a.status_code == 200
    assert rev_a.json()["total"] == 1

    # User B stays isolated
    prog_b = client.get("/api/v1/learning/progress", headers=headers_b)
    assert prog_b.status_code == 200
    assert prog_b.json()["studied_count"] == 0
    assert prog_b.json()["pending_review_count"] == 0
