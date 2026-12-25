"""Stage 4 tests: Feishu message builder, client, event deduplication, auto-registration, and runner."""

import json
from concurrent.futures import Future
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.agent.poetry_agent import PoetryAgent
from app.core.config import Settings
from app.database.connection import create_db_engine
from app.database.init_db import init_db
from app.integrations.feishu.client import FeishuClient, FeishuSendResult
from app.integrations.feishu.event_handler import (
    UNSUPPORTED_MSG_TYPE_REPLY,
    FeishuEventHandler,
    FeishuLongConnectionRunner,
)
from app.integrations.feishu.message_builder import (
    build_text_content,
    extract_text_from_event_content,
    split_text_chunks,
)
from app.integrations.llm.base import BaseLLMClient, LLMMessage, LLMResponse
from app.models.processed_event import ProcessedEvent
from app.models.user import User
from app.repositories.processed_event_repository import ProcessedEventRepository
from app.services.poem_service import PoemService


class StubLLM(BaseLLMClient):
    """Deterministic LLM stub for Feishu event integration tests."""

    def __init__(self, reply: str = "这是 AI 老师的测试回复。") -> None:
        self._reply = reply
        self.calls: list[list[LLMMessage]] = []

    def chat_completion(
        self,
        messages: list[LLMMessage],
        *,
        tools: list[dict[str, Any]] | None = None,
        temperature: float | None = None,
        max_tokens: int | None = None,
        timeout: int | None = None,
    ) -> LLMResponse:
        self.calls.append(messages)
        return LLMResponse(content=self._reply, model="fake-deepseek")


class RecordingSDKClient:
    """Fake lark-oapi client recording outbound CreateMessage calls."""

    def __init__(self, *, should_succeed: bool = True, fail_code: int = 99991) -> None:
        self.should_succeed = should_succeed
        self.fail_code = fail_code
        self.sent_requests: list[Any] = []
        self.im = SimpleNamespace(v1=SimpleNamespace(message=self))

    def create(self, request: Any) -> Any:
        self.sent_requests.append(request)
        if self.should_succeed:
            return SimpleNamespace(
                success=lambda: True,
                code=0,
                msg="ok",
                data=SimpleNamespace(message_id=f"om_msg_{len(self.sent_requests)}"),
            )
        return SimpleNamespace(
            success=lambda: False,
            code=self.fail_code,
            msg="mock feishu failure",
            data=None,
        )


def _make_feishu_event(
    *,
    event_id: str,
    open_id: str,
    text: str = "今日学习",
    message_type: str = "text",
    sender_type: str = "user",
    union_id: str = "on_union_1",
) -> Any:
    content = build_text_content(text) if message_type == "text" else "{}"
    return SimpleNamespace(
        header=SimpleNamespace(event_id=event_id),
        event=SimpleNamespace(
            sender=SimpleNamespace(
                sender_type=sender_type,
                sender_id=SimpleNamespace(open_id=open_id, union_id=union_id),
            ),
            message=SimpleNamespace(
                message_id="om_in_1",
                message_type=message_type,
                content=content,
                chat_type="p2p",
            ),
        ),
    )


def test_message_builder_parsing_and_chunking() -> None:
    """Message builder should clean @mentions and split oversized texts by line boundaries."""
    raw = json.dumps({"text": "@_user_1  解释第二句 "}, ensure_ascii=False)
    assert extract_text_from_event_content(raw) == "解释第二句"

    long_text = "\n".join([f"第{i}行诗词内容测试" for i in range(1, 20)])
    chunks = split_text_chunks(long_text, max_chars=40)
    assert len(chunks) > 1
    assert all(len(c) <= 40 for c in chunks)
    assert "\n".join(chunks) == long_text


def test_feishu_client_send_text_chunking_and_secret_redaction() -> None:
    """FeishuClient should split long messages, handle failures, and redact secrets."""
    sdk = RecordingSDKClient(should_succeed=True)
    client = FeishuClient(
        app_id="cli_test_app",
        app_secret="secret_should_not_leak",
        sdk_client=sdk,
    )

    long_reply = ("唐诗讲解段落\n" * 400).strip()
    results = client.send_text("ou_user_1", long_reply, max_chars=500)
    assert len(results) > 1
    assert all(r.success for r in results)
    assert len(sdk.sent_requests) == len(results)

    failing_sdk = RecordingSDKClient(should_succeed=False)
    failing_client = FeishuClient(
        app_id="cli_test_app",
        app_secret="secret_should_not_leak",
        sdk_client=failing_sdk,
    )
    fail_res = failing_client.send_message(
        receive_id="ou_user_1",
        msg_type="text",
        content=build_text_content("hello"),
    )
    assert fail_res.success is False
    assert fail_res.error_message is not None
    assert "secret_should_not_leak" not in fail_res.error_message


def test_processed_event_atomic_dedup(db_session: Session) -> None:
    """ProcessedEventRepository should block duplicate events while allowing retry after FAILED."""
    repo = ProcessedEventRepository()
    assert repo.try_acquire(db_session, "evt_dup_1") is True
    assert repo.try_acquire(db_session, "evt_dup_1") is False

    repo.mark_success(db_session, "evt_dup_1")
    assert repo.try_acquire(db_session, "evt_dup_1") is False

    assert repo.try_acquire(db_session, "evt_fail_1") is True
    repo.mark_failed(db_session, "evt_fail_1", "network timeout")
    assert repo.try_acquire(db_session, "evt_fail_1") is True


def test_event_handler_auto_registers_user_dedups_and_isolates(tmp_path: Path) -> None:
    """FeishuEventHandler should register new users, ignore duplicates, and isolate contexts."""
    db_url = f"sqlite:///{tmp_path / 'feishu_handler.db'}"
    engine = create_db_engine(db_url)
    TestingSession = sessionmaker(
        bind=engine, autocommit=False, autoflush=False, expire_on_commit=False
    )
    init_db(engine)

    with TestingSession() as db:
        poems = json.loads(Path("data/poems.json").read_text(encoding="utf-8"))
        PoemService().import_poems(db, poems)

    sdk = RecordingSDKClient(should_succeed=True)
    feishu_client = FeishuClient(
        app_id="cli_test", app_secret="sec_test", sdk_client=sdk
    )
    llm = StubLLM(reply="第二句“疑是地上霜。”把月光比作秋霜。")
    handler = FeishuEventHandler(
        feishu_client=feishu_client,
        agent=PoetryAgent(llm_client=llm),
        session_factory=TestingSession,
    )

    # 1. User A asks 今日学习 -> auto-registered & receives canonical poem
    fut1 = handler.on_message_receive(
        _make_feishu_event(event_id="evt_1", open_id="ou_feishu_a", text="今日学习")
    )
    assert isinstance(fut1, Future)
    fut1.result(timeout=5)

    # 2. Duplicate event_id -> skipped cleanly without sending another reply
    fut_dup = handler.on_message_receive(
        _make_feishu_event(event_id="evt_1", open_id="ou_feishu_a", text="今日学习")
    )
    assert fut_dup is None

    # 3. User A asks follow-up -> routed to LLM and replied
    fut2 = handler.on_message_receive(
        _make_feishu_event(event_id="evt_2", open_id="ou_feishu_a", text="解释第二句")
    )
    assert isinstance(fut2, Future)
    fut2.result(timeout=5)

    # 4. User B switches poem -> isolated from User A
    fut3 = handler.on_message_receive(
        _make_feishu_event(event_id="evt_3", open_id="ou_feishu_b", text="切换到《春望》")
    )
    assert isinstance(fut3, Future)
    fut3.result(timeout=5)

    # 5. Non-text message -> friendly guidance reply
    fut4 = handler.on_message_receive(
        _make_feishu_event(
            event_id="evt_4", open_id="ou_feishu_b", message_type="image"
        )
    )
    assert isinstance(fut4, Future)
    fut4.result(timeout=5)

    # 6. App/bot sender ignored
    assert (
        handler.on_message_receive(
            _make_feishu_event(
                event_id="evt_5", open_id="ou_bot", sender_type="app"
            )
        )
        is None
    )

    handler.shutdown()

    assert len(sdk.sent_requests) == 4
    last_body = json.loads(sdk.sent_requests[-1].request_body.content)
    assert last_body["text"] == UNSUPPORTED_MSG_TYPE_REPLY

    with TestingSession() as db:
        users = list(db.scalars(select(User).order_by(User.id.asc())).all())
        assert [u.feishu_open_id for u in users] == ["ou_feishu_a", "ou_feishu_b"]
        assert users[0].feishu_union_id == "on_union_1"
        assert users[0].current_poem_id != users[1].current_poem_id

        events = list(db.scalars(select(ProcessedEvent)).all())
        assert len(events) == 4
        assert all(ev.status == "SUCCESS" for ev in events)

    engine.dispose()


def test_long_connection_runner_skips_when_unconfigured() -> None:
    """Runner should not start WebSocket thread when credentials are empty or disabled."""
    disabled_runner = FeishuLongConnectionRunner(
        settings=Settings(
            _env_file=None,
            feishu_bot_enabled=False,
            feishu_app_id="cli_x",
            feishu_app_secret="sec_x",
        )
    )
    assert disabled_runner.start() is False
    disabled_runner.stop()

    unconfigured_runner = FeishuLongConnectionRunner(
        settings=Settings(
            _env_file=None,
            feishu_bot_enabled=True,
            feishu_app_id="",
            feishu_app_secret="",
        )
    )
    assert unconfigured_runner.start() is False
    unconfigured_runner.stop()
