"""Single PoetryAgent orchestrating routing, context, LLM tool calls, and persistence."""

from dataclasses import dataclass

from sqlalchemy.orm import Session

from app.agent.context_manager import ContextManager
from app.agent.intent_router import IntentRouter, RouteResult
from app.agent.prompt import build_system_prompt, format_canonical_poem_reply
from app.agent.tools import TOOL_DEFINITIONS, ToolExecutor
from app.core.logger import get_logger
from app.integrations.llm.base import (
    BaseLLMClient,
    LLMClientError,
    LLMMessage,
    LLMTimeoutError,
)
from app.integrations.llm.deepseek import DeepSeekClient
from app.models.poem import Poem
from app.models.user import User
from app.services.review_service import ReviewService

logger = get_logger(__name__)

FALLBACK_LLM_ERROR_REPLY = (
    "AI 老师暂时连接超时或繁忙，请稍后再试；你可以先发送“今日学习”查看原文与基础注释。"
)


@dataclass(slots=True)
class AgentReply:
    """Structured result returned by PoetryAgent after handling one user turn."""

    reply: str
    intent: str
    used_llm: bool
    poem_id: int | None
    poem_title: str | None
    model: str = ""


class PoetryAgent:
    """Main single-agent controller for Tang poetry study and interactive Q&A."""

    MAX_TOOL_ROUNDS = 3

    def __init__(
        self,
        llm_client: BaseLLMClient | None = None,
        context_manager: ContextManager | None = None,
        intent_router: IntentRouter | None = None,
        review_service: ReviewService | None = None,
    ) -> None:
        self.llm_client = llm_client or DeepSeekClient()
        self.context_manager = context_manager or ContextManager()
        self.intent_router = intent_router or IntentRouter()
        self.review_service = review_service or ReviewService(llm_client=self.llm_client)

    def _handle_deterministic(
        self,
        db: Session,
        user: User,
        route: RouteResult,
    ) -> tuple[str, Poem | None]:
        """Execute deterministic commands directly via repositories/services."""
        executor = ToolExecutor(db, user)

        if route.intent == "TODAY_POEM":
            poem = self.context_manager.resolve_current_poem(db, user)
            if poem is None:
                return "知识库中暂无可用诗词，请先导入诗词数据。", None
            return format_canonical_poem_reply(poem, heading="今日学习"), poem

        if route.intent == "SWITCH_POEM":
            title = route.params.get("title", "").strip()
            self.review_service.quiz_repo.cancel_active_for_user(db, user.id)
            res = executor.get_poem_by_title(title=title, switch_context=True)
            if not res.get("found"):
                current = self.context_manager.resolve_current_poem(db, user)
                return f"未在知识库中找到《{title}》，当前学习诗词保持不变。", current
            switched_poem = self.context_manager.poem_repo.get_by_id(
                db, res["poem"]["id"]
            )
            assert switched_poem is not None
            return (
                f"已为你将当前学习诗词切换为《{switched_poem.title}》（{switched_poem.author}）。\n\n"
                f"【原文】\n{switched_poem.content}\n\n"
                f"现在可以围绕《{switched_poem.title}》继续提问，比如“解释第一句”或“赏析这首诗”。",
                switched_poem,
            )

        if route.intent in ("QUIZ", "TODAY_QUIZ"):
            quiz = self.review_service.start_quiz(
                db,
                feishu_open_id=user.feishu_open_id,
                quiz_type=route.params.get("quiz_type"),
                use_today_mainline=(route.intent == "TODAY_QUIZ"),
            )
            poem = self.context_manager.poem_repo.get_by_id(db, quiz.poem_id)
            return quiz.question_text, poem

        if route.intent == "CANCEL_QUIZ":
            cancelled = self.review_service.quiz_repo.cancel_active_for_user(db, user.id)
            current = self.context_manager.resolve_current_poem(db, user)
            if cancelled:
                return "已退出当前背诵测试，可以随时继续提问或再发送“考考我”。", current
            return "当前没有进行中的背诵测试。", current

        if route.intent == "PREVIEW_NEXT":
            next_poem = self.context_manager.poem_repo.get_next_active_from_sequence(
                db, user.next_sequence_no
            )
            current = self.context_manager.resolve_current_poem(db, user)
            if next_poem is None:
                return "当前已到达题库最后一首，暂无更多后续诗词。", current
            return (
                f"下一首计划学习（预览，不改变正式推送进度）：第 {next_poem.sequence_no} 首\n"
                f"《{next_poem.title}》 · [{next_poem.dynasty}] {next_poem.author}\n\n"
                f"{next_poem.content}",
                current,
            )

        if route.intent == "PROGRESS":
            progress = executor.get_learning_progress()
            reviews = self.review_service.get_review_items(
                db, feishu_open_id=user.feishu_open_id, due_only=False
            )
            _, total_poems = self.context_manager.poem_repo.list_poems(
                db, skip=0, limit=1, active_only=True
            )
            current = self.context_manager.resolve_current_poem(db, user)
            push_text = "已开启" if progress["push_enabled"] else "已暂停"
            due_count = sum(1 for r in reviews if r["is_due"])
            return (
                f"【我的学习进度】\n"
                f"- 当前学习诗词：{progress['current_poem_title'] or '暂无'}\n"
                f"- 主线下一首序号：第 {progress['next_sequence_no']} 首（题库共 {total_poems} 首）\n"
                f"- 已学习/接触：{progress['studied_count']} 首\n"
                f"- 已完成：{progress['completed_count']} 首\n"
                f"- 已背诵：{progress['memorized_count']} 首\n"
                f"- 待复习：{len(reviews)} 首（其中今日已到期：{due_count} 首）\n"
                f"- 每日推送状态：{push_text}",
                current,
            )

        if route.intent == "REVIEW_LIST":
            review_items = self.review_service.get_review_items(
                db, feishu_open_id=user.feishu_open_id, due_only=False
            )
            current = self.context_manager.resolve_current_poem(db, user)
            if not review_items:
                return "当前暂无待复习诗词。", current
            lines = []
            for item in review_items:
                due_tag = "【今日到期】" if item["is_due"] else f"计划日期：{item['review_date']}"
                lines.append(f"- 《{item['title']}》（{item['author']} · {due_tag}）")
            return "【待复习诗词列表】\n" + "\n".join(lines), current

        if route.intent == "PAUSE_PUSH":
            user.push_enabled = False
            db.flush()
            current = self.context_manager.resolve_current_poem(db, user)
            return "已为你暂停每日诗词推送。随时发送“恢复推送”即可重新开启。", current

        if route.intent == "RESUME_PUSH":
            user.push_enabled = True
            db.flush()
            current = self.context_manager.resolve_current_poem(db, user)
            return (
                f"已为你恢复每日诗词推送（每天 {user.push_time}，时区 {user.timezone}）。",
                current,
            )

        current = self.context_manager.resolve_current_poem(db, user)
        return "暂未识别该指令，请直接提出你的问题。", current

    def _run_llm_loop(
        self,
        db: Session,
        user: User,
        user_message: str,
        *,
        task_hint: str = "",
    ) -> tuple[str, Poem | None, str]:
        """Run bounded LLM chat/tool-calling loop grounded in database knowledge."""
        ctx = self.context_manager.load_context(db, user)
        system_content = build_system_prompt(ctx.current_poem, ctx.learning_summary)
        if task_hint:
            system_content = f"{system_content}\n\n【本次交互任务指引】\n{task_hint}"

        messages: list[LLMMessage] = [
            LLMMessage(role="system", content=system_content),
            *ctx.history_messages,
            LLMMessage(role="user", content=user_message),
        ]

        executor = ToolExecutor(db, user)
        model_used = ""

        for _ in range(self.MAX_TOOL_ROUNDS):
            response = self.llm_client.chat_completion(messages, tools=TOOL_DEFINITIONS)
            model_used = response.model
            if not response.tool_calls:
                reply_text = response.content or FALLBACK_LLM_ERROR_REPLY
                active_poem = self.context_manager.resolve_current_poem(db, user)
                return reply_text, active_poem, model_used

            messages.append(
                LLMMessage(
                    role="assistant",
                    content=response.content or None,
                    tool_calls=response.tool_calls,
                )
            )
            for tc in response.tool_calls:
                tool_output = executor.execute(tc.name, tc.arguments)
                messages.append(
                    LLMMessage(
                        role="tool",
                        tool_call_id=tc.id,
                        content=tool_output,
                    )
                )

        # Final synthesis turn without tools if tool rounds exhausted
        final_response = self.llm_client.chat_completion(messages, tools=None)
        active_poem = self.context_manager.resolve_current_poem(db, user)
        return (
            final_response.content or FALLBACK_LLM_ERROR_REPLY,
            active_poem,
            final_response.model or model_used,
        )

    def handle_message(
        self,
        db: Session,
        *,
        feishu_open_id: str,
        message: str,
        forced_intent: str | None = None,
        task_hint: str = "",
        poem_id_override: int | None = None,
        quiz_type: str | None = None,
    ) -> AgentReply:
        """Process one user turn with isolated context, routing, quiz grading, and persistence."""
        try:
            user = self.context_manager.get_or_create_user(db, feishu_open_id)
            if poem_id_override is not None:
                poem_override = self.context_manager.poem_repo.get_by_id(
                    db, poem_id_override
                )
                if poem_override is not None:
                    self.review_service.quiz_repo.cancel_active_for_user(db, user.id)
                    self.context_manager.user_repo.update_progress(
                        db, user, current_poem_id=poem_override.id
                    )

            if forced_intent == "QUIZ":
                route = RouteResult(
                    intent="QUIZ",
                    handler_type="deterministic",
                    params={"quiz_type": quiz_type} if quiz_type else {},
                )
            elif forced_intent:
                route = RouteResult(intent=forced_intent, handler_type="llm")
            else:
                route = self.intent_router.route(message)

            used_llm = False
            model_used = ""

            if route.handler_type == "deterministic":
                reply_text, active_poem = self._handle_deterministic(db, user, route)
                if route.intent == "QUIZ" and quiz_type == "meaning":
                    used_llm = False
            else:
                active_quiz = self.review_service.quiz_repo.get_active_by_user(db, user.id)
                if active_quiz is not None and not forced_intent:
                    grade_res = self.review_service.submit_quiz_answer(
                        db, feishu_open_id=feishu_open_id, answer=message
                    )
                    reply_text = grade_res.feedback
                    active_poem = self.context_manager.poem_repo.get_by_id(
                        db, grade_res.poem_id
                    )
                    route = RouteResult(intent="QUIZ_ANSWER", handler_type="deterministic")
                else:
                    used_llm = True
                    try:
                        reply_text, active_poem, model_used = self._run_llm_loop(
                            db,
                            user,
                            message,
                            task_hint=task_hint,
                        )
                    except (LLMTimeoutError, LLMClientError) as exc:
                        logger.warning(
                            "LLM call failed for user=%s intent=%s: %s",
                            feishu_open_id,
                            route.intent,
                            exc,
                        )
                        active_poem = self.context_manager.resolve_current_poem(db, user)
                        reply_text = FALLBACK_LLM_ERROR_REPLY

            self.context_manager.save_turn(
                db,
                user=user,
                poem=active_poem,
                user_message=message,
                assistant_message=reply_text,
                increment_question_count=used_llm,
            )
            db.commit()

            return AgentReply(
                reply=reply_text,
                intent=route.intent,
                used_llm=used_llm,
                poem_id=active_poem.id if active_poem else None,
                poem_title=active_poem.title if active_poem else None,
                model=model_used,
            )
        except Exception:
            db.rollback()
            raise
