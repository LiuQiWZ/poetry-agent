"""Stage 3 tests: LLM client, intent router, context isolation, tools, PoetryAgent, and chat API."""

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from openai import APITimeoutError
from sqlalchemy.orm import Session

from app.agent.context_manager import ContextManager
from app.agent.intent_router import IntentRouter
from app.agent.poetry_agent import FALLBACK_LLM_ERROR_REPLY, PoetryAgent
from app.core.config import Settings
from app.integrations.llm.base import (
    BaseLLMClient,
    LLMClientError,
    LLMMessage,
    LLMResponse,
    LLMTimeoutError,
    LLMToolCall,
)
from app.integrations.llm.deepseek import DeepSeekClient
from app.services.chat_service import ChatService
from app.services.poem_service import PoemService


class FakeLLMClient(BaseLLMClient):
    """Deterministic stub LLM supporting scripted replies, tool calls, and error injection."""

    def __init__(self, responses: list[LLMResponse | Exception]) -> None:
        self._responses = list(responses)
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
        if not self._responses:
            return LLMResponse(content="默认测试回复", model="fake-deepseek")
        next_item = self._responses.pop(0)
        if isinstance(next_item, Exception):
            raise next_item
        return next_item


def _seed_poems(db: Session, count: int = 10) -> None:
    poems = json.loads(Path("data/poems.json").read_text(encoding="utf-8"))[:count]
    PoemService().import_poems(db, poems)


def test_intent_router_hybrid_classification() -> None:
    """Explicit commands should route deterministically while open queries route to LLM."""
    router = IntentRouter()

    assert router.route("今日学习").handler_type == "deterministic"
    assert router.route("今天学习哪首诗？").intent == "TODAY_POEM"

    switch_res = router.route("切换到《春望》")
    assert switch_res.handler_type == "deterministic"
    assert switch_res.intent == "SWITCH_POEM"
    assert switch_res.params["title"] == "春望"

    assert router.route("下一首").intent == "PREVIEW_NEXT"
    assert router.route("我的进度").intent == "PROGRESS"
    assert router.route("复习列表").intent == "REVIEW_LIST"
    assert router.route("暂停推送").intent == "PAUSE_PUSH"
    assert router.route("恢复推送").intent == "RESUME_PUSH"

    assert router.route("解释第二句。").handler_type == "llm"
    assert router.route("解释第二句。").intent == "EXPLAIN"
    assert router.route("这里的“疑”是什么意思？").intent == "EXPLAIN"
    assert router.route("为什么诗人这样写？").intent == "APPRECIATE"
    assert router.route("介绍作者的相关经历。").intent == "AUTHOR_OR_BG"
    assert router.route("考考我").intent == "QUIZ"


def test_deepseek_client_config_and_timeout_handling() -> None:
    """DeepSeekClient should validate config, sanitize keys, and map timeout errors."""
    missing_key_client = DeepSeekClient(
        settings=Settings(_env_file=None, deepseek_api_key="", deepseek_model="deepseek-chat")
    )
    with pytest.raises(LLMClientError):
        missing_key_client.chat_completion([LLMMessage(role="user", content="你好")])

    class TimeoutFakeOpenAI:
        class chat:
            class completions:
                @staticmethod
                def create(**_: Any) -> Any:
                    req = httpx.Request("POST", "https://api.deepseek.com/chat/completions")
                    raise APITimeoutError(request=req)

    timeout_client = DeepSeekClient(
        api_key="sk-test-secret-never-log",
        model="deepseek-chat",
        client=TimeoutFakeOpenAI(),
    )
    with pytest.raises(LLMTimeoutError):
        timeout_client.chat_completion([LLMMessage(role="user", content="你好")])


def test_multi_turn_dialogue_and_tool_calling(db_session: Session) -> None:
    """Simulate the 5-turn Stage 3 acceptance dialogue including tool calls and history."""
    _seed_poems(db_session, count=10)

    fake_llm = FakeLLMClient(
        responses=[
            # Turn 2: tool call -> explain_poem -> final response
            LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(
                        id="call_1",
                        name="explain_poem",
                        arguments='{"target": "第二句"}',
                    )
                ],
                model="fake-deepseek",
            ),
            LLMResponse(
                content="第二句“疑是地上霜。”意思是诗人怀疑月光像铺在地上的白霜。",
                model="fake-deepseek",
            ),
            # Turn 3: follow-up on character '疑'
            LLMResponse(
                content="“疑”在古汉语中作“好像、怀疑”讲，在“疑是地上霜”里写出月光的洁白错觉。",
                model="fake-deepseek",
            ),
            # Turn 4: why did the poet write this way
            LLMResponse(
                content="诗人先写低头见霜色，再抬头望明月，借视觉错觉自然引出思乡之情。",
                model="fake-deepseek",
            ),
            # Turn 5: author info tool call
            LLMResponse(
                content="",
                tool_calls=[
                    LLMToolCall(id="call_2", name="get_author_info", arguments="{}")
                ],
                model="fake-deepseek",
            ),
            LLMResponse(
                content="本诗作者是唐代诗人李白；关于此诗具体创作年份史料未确载，属常见说法。",
                model="fake-deepseek",
            ),
        ]
    )

    agent = PoetryAgent(llm_client=fake_llm)
    open_id = "ou_stage3_tester"

    r1 = agent.handle_message(db_session, feishu_open_id=open_id, message="今天学习哪首诗？")
    assert r1.used_llm is False
    assert r1.poem_title == "静夜思"
    assert "床前明月光，" in r1.reply

    r2 = agent.handle_message(db_session, feishu_open_id=open_id, message="解释第二句。")
    assert r2.used_llm is True
    assert "疑是地上霜" in r2.reply

    r3 = agent.handle_message(
        db_session, feishu_open_id=open_id, message="这里的“疑”是什么意思？"
    )
    assert "好像" in r3.reply
    # Verify Turn 3 received Turn 1 & Turn 2 history in messages
    turn3_messages = fake_llm.calls[2]
    assert any("今天学习哪首诗？" in (m.content or "") for m in turn3_messages)
    assert any("解释第二句。" in (m.content or "") for m in turn3_messages)
    assert "【当前学习诗词" in (turn3_messages[0].content or "")

    r4 = agent.handle_message(
        db_session, feishu_open_id=open_id, message="为什么诗人这样写？"
    )
    assert "思乡" in r4.reply

    r5 = agent.handle_message(
        db_session, feishu_open_id=open_id, message="介绍作者的相关经历。"
    )
    assert "李白" in r5.reply


def test_user_context_isolation_and_switching_poem(db_session: Session) -> None:
    """Switching poem for user A must update A's context without affecting B or next_sequence_no."""
    _seed_poems(db_session, count=10)
    fake_llm = FakeLLMClient(
        responses=[
            LLMResponse(content="这是《春望》的解释。", model="fake-deepseek"),
            LLMResponse(content="这是《静夜思》的解释。", model="fake-deepseek"),
        ]
    )
    agent = PoetryAgent(llm_client=fake_llm)

    switch_reply = agent.handle_message(
        db_session, feishu_open_id="ou_alice", message="切换到《春望》"
    )
    assert switch_reply.poem_title == "春望"
    assert "国破山河在，" in switch_reply.reply

    alice_reply = agent.handle_message(
        db_session, feishu_open_id="ou_alice", message="解释第一句"
    )
    assert alice_reply.poem_title == "春望"
    assert "《春望》" in (fake_llm.calls[0][0].content or "")

    bob_reply = agent.handle_message(
        db_session, feishu_open_id="ou_bob", message="解释第一句"
    )
    assert bob_reply.poem_title == "静夜思"
    assert "《静夜思》" in (fake_llm.calls[1][0].content or "")

    # Switching must not advance Alice's official next_sequence_no
    alice_today = PoemService().get_today_poem_for_user(db_session, "ou_alice")
    assert alice_today.next_sequence_no == 1


def test_llm_timeout_returns_graceful_fallback(db_session: Session) -> None:
    """LLM timeout should return friendly guidance instead of raising 500."""
    _seed_poems(db_session, count=2)
    failing_llm = FakeLLMClient(responses=[LLMTimeoutError("timed out")])
    agent = PoetryAgent(llm_client=failing_llm)

    res = agent.handle_message(
        db_session, feishu_open_id="ou_timeout", message="解释一下这首诗"
    )
    assert res.reply == FALLBACK_LLM_ERROR_REPLY
    assert res.poem_title == "静夜思"


def test_conversation_history_window_limit(db_session: Session) -> None:
    """ContextManager should bound history messages to configured limit."""
    _seed_poems(db_session, count=2)
    settings = Settings(_env_file=None, conversation_history_limit=4)
    ctx_mgr = ContextManager(settings=settings)
    fake_llm = FakeLLMClient(
        responses=[LLMResponse(content=f"回复 {i}") for i in range(6)]
    )
    agent = PoetryAgent(llm_client=fake_llm, context_manager=ctx_mgr)

    for i in range(5):
        agent.handle_message(db_session, feishu_open_id="ou_window", message=f"第{i}问")

    # On the 5th call (index 4), history should be capped at 4 messages (2 turns)
    last_call_messages = fake_llm.calls[-1]
    history_only = [m for m in last_call_messages if m.role in ("user", "assistant")]
    # history_only includes 4 prior history messages + 1 current user message = 5
    assert len(history_only) == 5


def test_chat_http_endpoints(client: TestClient) -> None:
    """Chat API endpoints should handle ask/explain/appreciate/quiz/history cleanly."""
    from app.api.chat import get_chat_service

    poems = json.loads(Path("data/poems.json").read_text(encoding="utf-8"))[:3]
    client.post(
        "/api/v1/poems/import",
        json={"poems": poems},
        headers={"Authorization": "Bearer test-admin-token"},
    )

    fake_llm = FakeLLMClient(
        responses=[
            LLMResponse(content="白话解释：疑是好像的意思。", model="fake-deepseek"),
            LLMResponse(content="赏析：以霜喻月光，清冷动人。", model="fake-deepseek"),
            LLMResponse(content="请填空：床前明月光，________。", model="fake-deepseek"),
        ]
    )
    stub_service = ChatService(agent=PoetryAgent(llm_client=fake_llm))
    client.app.dependency_overrides[get_chat_service] = lambda: stub_service

    headers = {"X-User-Open-Id": "ou_http_user"}

    ask_today = client.post(
        "/api/v1/chat/ask",
        json={"message": "今日学习"},
        headers=headers,
    )
    assert ask_today.status_code == 200
    assert ask_today.json()["used_llm"] is False
    assert ask_today.json()["poem_title"] == "静夜思"

    explain_resp = client.post(
        "/api/v1/chat/explain",
        json={"target": "疑"},
        headers=headers,
    )
    assert explain_resp.status_code == 200
    assert explain_resp.json()["intent"] == "EXPLAIN"
    assert "疑" in explain_resp.json()["reply"]

    appreciate_resp = client.post(
        "/api/v1/chat/appreciate",
        json={"aspect": "意象"},
        headers=headers,
    )
    assert appreciate_resp.status_code == 200
    assert appreciate_resp.json()["intent"] == "APPRECIATE"

    quiz_resp = client.post(
        "/api/v1/chat/quiz",
        json={"quiz_type": "fill_blank"},
        headers=headers,
    )
    assert quiz_resp.status_code == 200
    assert quiz_resp.json()["intent"] == "QUIZ"
    assert "床前明月光" in quiz_resp.json()["reply"]

    history_resp = client.get("/api/v1/chat/history", headers=headers)
    assert history_resp.status_code == 200
    assert history_resp.json()["total"] == 8

    # User isolation: another user has empty history
    other_history = client.get(
        "/api/v1/chat/history", headers={"X-User-Open-Id": "ou_other_user"}
    )
    assert other_history.status_code == 200
    assert other_history.json()["total"] == 0

    # Nonexistent poem_id returns 404
    missing_poem = client.post(
        "/api/v1/chat/explain",
        json={"target": "第一句", "poem_id": 9999},
        headers=headers,
    )
    assert missing_poem.status_code == 404
