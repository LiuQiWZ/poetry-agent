"""Single PoetryAgent orchestrating routing, context, LLM tool calls, and persistence."""

from datetime import datetime
import re
from dataclasses import dataclass
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from app.agent.context_manager import ContextManager
from app.agent.intent_router import IntentRouter, RouteResult
from app.agent.prompt import build_system_prompt, format_canonical_poem_reply
from app.agent.tools import TOOL_DEFINITIONS, ToolExecutor
from app.core.constants import MAX_DAILY_PUSH_COUNT, MIN_DAILY_PUSH_COUNT
from app.core.exceptions import AppException, ResourceNotFoundError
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
from app.services.learning_service import LearningService
from app.services.review_service import ReviewService
from app.services.weekly_report_service import WeeklyReportService

logger = get_logger(__name__)

_TIME_INPUT_RE = re.compile(r"^(\d{1,2})\s*[:：]\s*(\d{2})$")
_CHINESE_NUM_MAP = {
    "一": 1,
    "二": 2,
    "两": 2,
    "三": 3,
    "四": 4,
    "五": 5,
    "六": 6,
    "七": 7,
    "八": 8,
    "九": 9,
    "十": 10,
}

HELP_MENU_TEXT = (
    "【Poetry Agent 常用指令指南】\n\n"
    "1. 日常学习与问答\n"
    "- 今日学习：查看当前学习诗词的完整资料\n"
    "- 下一首：预览主线下一首（不推进正式进度）\n"
    "- 切换到《诗名》：切换当前问答诗词（不影响每日推送顺序）\n"
    "- 朗读这首诗 / 男声朗读 / 朗读《诗名》：发送普通话语音朗读\n"
    "- 诗人/题材专题与对比：如“李白专题”“边塞诗专题”“对比《静夜思》和《望月怀远》”\n"
    "- 直接提问：如“解释第二句”“这里的疑是什么意思”“介绍作者”“赏析这首诗”\n\n"
    "2. 背诵测试与复习\n"
    "- 考考我（或 考考我 填空/接龙/默写/诗意）：针对当前诗词出题\n"
    "- 今日背诵：针对今日主线诗词出题\n"
    "- 提示一下 / 换一题 / 退出测试：答题过程中获取防剧透线索、换题或退出\n"
    "- 复习列表：查看待复习与已到期诗词\n\n"
    "3. 统计、学习计划与推送设置\n"
    "- 我的进度：查看已学、已背、连续打卡天数与推送状态\n"
    "- 我的学习计划：查看每日推送篇数、时间与预计完成天数\n"
    "- 跳过这首 / 跳过 N 首 / 跳到第 N 首 / 从《诗名》开始 / 再来一首：自定义推进进度\n"
    "- 设置每天推送 N 首（1～5 首）：自定义每日推送数量\n"
    "- 学习周报：查看本周学习统计、通过率与待复习重点\n"
    "- 暂停推送 / 恢复推送：开关每日自动推送\n"
    "- 设置推送时间 HH:MM（如：设置推送时间 08:30）\n"
    "- 设置时区 <IANA时区>（如：设置时区 Asia/Shanghai）"
)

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
    audio_poem_id: int | None = None
    audio_voice_id: str | None = None


class PoetryAgent:
    """Main single-agent controller for Tang poetry study and interactive Q&A."""

    MAX_TOOL_ROUNDS = 3

    def __init__(
        self,
        llm_client: BaseLLMClient | None = None,
        context_manager: ContextManager | None = None,
        intent_router: IntentRouter | None = None,
        review_service: ReviewService | None = None,
        weekly_report_service: WeeklyReportService | None = None,
        learning_service: LearningService | None = None,
    ) -> None:
        self.llm_client = llm_client or DeepSeekClient()
        self.context_manager = context_manager or ContextManager()
        self.intent_router = intent_router or IntentRouter()
        self.review_service = review_service or ReviewService(llm_client=self.llm_client)
        self.weekly_report_service = weekly_report_service or WeeklyReportService()
        self.learning_service = learning_service or LearningService(
            review_service=self.review_service,
            weekly_report_service=self.weekly_report_service,
        )

    def _handle_deterministic(
        self,
        db: Session,
        user: User,
        route: RouteResult,
    ) -> tuple[str, Poem | None]:
        """Execute deterministic commands directly via repositories/services."""
        executor = ToolExecutor(db, user)

        if route.intent == "HELP":
            current = self.context_manager.resolve_current_poem(db, user)
            return HELP_MENU_TEXT, current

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

        if route.intent == "QUIZ_HINT":
            hint_res = self.review_service.get_active_quiz_hint(
                db, feishu_open_id=user.feishu_open_id
            )
            if hint_res is None:
                current = self.context_manager.resolve_current_poem(db, user)
                return "当前没有进行中的背诵测试，发送“考考我”即可开始。", current
            return hint_res

        if route.intent == "QUIZ_SWAP":
            swapped = self.review_service.swap_active_quiz(
                db,
                feishu_open_id=user.feishu_open_id,
                quiz_type=route.params.get("quiz_type"),
            )
            if swapped is None:
                current = self.context_manager.resolve_current_poem(db, user)
                return "当前没有进行中的背诵测试，发送“考考我”即可开始。", current
            poem = self.context_manager.poem_repo.get_by_id(db, swapped.poem_id)
            return swapped.question_text, poem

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
            current_streak, _ = self.weekly_report_service.get_user_streaks(db, user)
            plan = self.learning_service.get_study_plan(db, user.feishu_open_id)
            return (
                f"【我的学习进度】\n"
                f"- 当前学习诗词：{progress['current_poem_title'] or '暂无'}\n"
                f"- 主线下一首序号：第 {progress['next_sequence_no']} 首（题库共 {total_poems} 首）\n"
                f"- 每日推送计划：每天 {plan.daily_push_count} 首（{user.push_time} · {user.timezone} · {push_text}）\n"
                f"- 连续学习打卡：{current_streak} 天\n"
                f"- 已学习/接触：{progress['studied_count']} 首\n"
                f"- 已完成：{progress['completed_count']} 首\n"
                f"- 已背诵：{progress['memorized_count']} 首\n"
                f"- 待复习：{len(reviews)} 首（其中今日已到期：{due_count} 首）",
                current,
            )

        if route.intent == "VIEW_STUDY_PLAN":
            plan = self.learning_service.get_study_plan(db, user.feishu_open_id)
            current = self.context_manager.resolve_current_poem(db, user)
            push_text = "已开启" if plan.push_enabled else "已暂停"
            return (
                f"【我的学习计划】\n"
                f"- 每日推送数量：每天 {plan.daily_push_count} 首（支持 1～5 首）\n"
                f"- 每日推送时间：{plan.push_time}（{plan.timezone} · {push_text}）\n"
                f"- 当前学习诗词：{plan.current_poem_title or '暂无'}\n"
                f"- 下次推送起始：第 {plan.next_sequence_no} 首（剩余 {plan.remaining_poems}/{plan.total_poems} 首）\n"
                f"- 按当前节奏预计：{plan.estimated_days_remaining} 天学完\n\n"
                f"常用调整指令：\n"
                f"- “设置每天推送 2 首” / “跳过这首” / “跳过 3 首” / “跳到第 20 首” / “再来一首”",
                current,
            )

        if route.intent == "SET_DAILY_PUSH_COUNT":
            current = self.context_manager.resolve_current_poem(db, user)
            raw_count = route.params.get("count", "").strip()
            parsed_count: int | None = None
            if raw_count.isdigit():
                parsed_count = int(raw_count)
            elif raw_count in _CHINESE_NUM_MAP:
                parsed_count = _CHINESE_NUM_MAP[raw_count]

            if parsed_count is None or not (
                MIN_DAILY_PUSH_COUNT <= parsed_count <= MAX_DAILY_PUSH_COUNT
            ):
                return (
                    f"每日推送数量目前支持 {MIN_DAILY_PUSH_COUNT}～{MAX_DAILY_PUSH_COUNT} 首，例如：设置每天推送 2 首",
                    current,
                )
            plan = self.learning_service.update_study_plan(
                db, feishu_open_id=user.feishu_open_id, daily_push_count=parsed_count
            )
            return (
                f"已将你的每日推送数量调整为每天 {plan.daily_push_count} 首"
                f"（每天 {plan.push_time} 推送，剩余 {plan.remaining_poems} 首，预计 {plan.estimated_days_remaining} 天学完）。",
                current,
            )

        if route.intent == "ADVANCE_PROGRESS":
            raw_skip = route.params.get("skip_count")
            raw_seq = route.params.get("target_sequence_no")
            raw_title = route.params.get("target_title")
            mark_mastered = route.params.get("mark_mastered") == "true"

            skip_count = int(raw_skip) if raw_skip and raw_skip.isdigit() else None
            target_seq = int(raw_seq) if raw_seq and raw_seq.isdigit() else None
            if skip_count is not None and skip_count < 1:
                current = self.context_manager.resolve_current_poem(db, user)
                return "跳过数量至少为 1 首，例如：跳过这首 或 跳过 3 首。", current

            try:
                res = self.learning_service.advance_progress(
                    db,
                    feishu_open_id=user.feishu_open_id,
                    skip_count=skip_count,
                    target_sequence_no=target_seq,
                    target_title=raw_title,
                    mark_current_mastered=mark_mastered,
                )
            except (ResourceNotFoundError, AppException) as exc:
                current = self.context_manager.resolve_current_poem(db, user)
                return f"未能调整进度：{exc.message}。请确认序号或诗名在题库范围内。", current

            new_poem = (
                self.context_manager.poem_repo.get_by_id(db, res.current_poem_id)
                if res.current_poem_id is not None
                else None
            )
            if new_poem is not None and not res.completed_corpus:
                reply = (
                    f"{res.message}\n\n"
                    f"【当前新诗 · 第 {new_poem.sequence_no} 首】\n"
                    f"《{new_poem.title}》 · [{new_poem.dynasty}] {new_poem.author}\n\n"
                    f"{new_poem.content}\n\n"
                    f"可以发送“今日学习”查看完整译注，或“跳过这首”“再来一首”。"
                )
            else:
                reply = res.message
            return reply, new_poem

        if route.intent == "WEEKLY_REPORT":
            report = self.weekly_report_service.build_weekly_report(
                db, user.feishu_open_id
            )
            current = self.context_manager.resolve_current_poem(db, user)
            return report.report_text, current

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

        if route.intent == "SET_PUSH_TIME":
            current = self.context_manager.resolve_current_poem(db, user)
            raw_time = route.params.get("push_time", "").strip()
            match = _TIME_INPUT_RE.match(raw_time)
            if not match:
                return (
                    "推送时间格式不正确，请使用 24 小时制 HH:MM，例如：设置推送时间 08:30",
                    current,
                )
            hour = int(match.group(1))
            minute = int(match.group(2))
            if not (0 <= hour <= 23 and 0 <= minute <= 59):
                return (
                    "推送时间超出范围（小时 00~23，分钟 00~59），例如：设置推送时间 08:30",
                    current,
                )
            normalized_time = f"{hour:02d}:{minute:02d}"
            user.push_time = normalized_time
            db.flush()
            return (
                f"已将你的每日推送时间更新为 {normalized_time}（当前时区：{user.timezone}），下次扫描即时生效。",
                current,
            )

        if route.intent == "SET_TIMEZONE":
            current = self.context_manager.resolve_current_poem(db, user)
            tz_name = route.params.get("timezone", "").strip()
            if not tz_name:
                return (
                    "请提供标准 IANA 时区名，例如：设置时区 Asia/Singapore 或 设置时区 Asia/Shanghai",
                    current,
                )
            try:
                tz_obj = ZoneInfo(tz_name)
            except ZoneInfoNotFoundError:
                return (
                    f"未识别的时区“{tz_name}”，请使用标准 IANA 时区（如 Asia/Singapore、Asia/Shanghai、America/New_York）。",
                    current,
                )
            user.timezone = tz_name
            db.flush()
            local_now = datetime.now(ZoneInfo("UTC")).astimezone(tz_obj).strftime("%Y-%m-%d %H:%M")
            return (
                f"已将你的时区更新为 {tz_name}（当地当前时间：{local_now}，推送时间仍为 {user.push_time}）。",
                current,
            )

        if route.intent == "READ_ALOUD":
            title = route.params.get("title", "").strip()
            if title:
                poem = self.context_manager.poem_repo.get_by_title(db, title)
                if poem is None:
                    current = self.context_manager.resolve_current_poem(db, user)
                    return f"未在知识库中找到《{title}》，无法生成语音朗读。", current
            else:
                poem = self.context_manager.resolve_current_poem(db, user)
                if poem is None:
                    return "知识库中暂无可用诗词，请先导入诗词数据。", None
            return (
                f"已为你准备《{poem.title}》（{poem.author}）的语音朗读，请稍候查收语音消息。",
                poem,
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

    def _build_multi_poem_hint(
        self, db: Session, user: User, route: RouteResult, base_hint: str
    ) -> str:
        """Pre-ground TOPIC_STUDY and COMPARE_POEMS turns with authoritative KB poems."""
        executor = ToolExecutor(db, user)
        if route.intent == "TOPIC_STUDY":
            topic = route.params.get("topic", "").strip()
            res = executor.search_poems_by_topic(topic=topic, limit=8)
            poems = res.get("poems") or []
            if poems:
                snippets = [
                    f"- 第{p['sequence_no']}首《{p['title']}》（{p['author']}·{p['category']}）：{' / '.join(p['lines'])}\n"
                    f"  赏析要点：{p['appreciation']}"
                    for p in poems
                ]
                grounding = (
                    f"以下是系统知识库中与“{topic}”相关的权威收录篇目（共检索到 {len(poems)} 首，严禁篡改原文）：\n"
                    + "\n".join(snippets)
                    + "\n请结合上述收录篇目，从代表作、常见意象、艺术风格与学习建议角度做专题梳理。"
                )
            else:
                grounding = (
                    f"系统知识库中未检索到与“{topic}”直接匹配的篇目。"
                    "请如实说明当前《唐诗三百首》收录篇目中暂无直接匹配，切勿编造不存在的篇目。"
                )
            return f"{base_hint}\n\n{grounding}".strip()

        if route.intent == "COMPARE_POEMS":
            raw_titles = route.params.get("titles", "")
            titles = [t for t in raw_titles.split("|") if t.strip()]
            res = executor.compare_poems(titles=titles)
            poems = res.get("poems") or []
            missing = res.get("missing_titles") or []
            parts = []
            for p in poems:
                parts.append(
                    f"【第{p['sequence_no']}首《{p['title']}》（{p['author']}·{p['category']}）】\n"
                    f"原文：{' '.join(p['lines'])}\n"
                    f"译文：{p['translation']}\n"
                    f"背景（{p['background']['confidence']}）：{p['background']['text']}\n"
                    f"赏析：{p['appreciation']}"
                )
            if missing:
                parts.append(f"注：知识库中未找到以下篇目：{'、'.join(missing)}，请如实提示用户。")
            parts.append("请严格依据上述知识库原文与资料，从题材意象、结构章法、情感表达与语言风格对比分析。")
            return f"{base_hint}\n\n" + "\n\n".join(parts)

        return base_hint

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
            audio_poem_id: int | None = None
            audio_voice_id: str | None = None

            if route.handler_type == "deterministic":
                reply_text, active_poem = self._handle_deterministic(db, user, route)
                if route.intent == "QUIZ" and quiz_type == "meaning":
                    used_llm = False
                if route.intent == "READ_ALOUD" and active_poem is not None and "未在知识库" not in reply_text and "暂无可用诗词" not in reply_text:
                    audio_poem_id = active_poem.id
                    audio_voice_id = route.params.get("voice_id") or None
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
                    effective_hint = self._build_multi_poem_hint(
                        db, user, route, task_hint
                    )
                    try:
                        reply_text, active_poem, model_used = self._run_llm_loop(
                            db,
                            user,
                            message,
                            task_hint=effective_hint,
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
                audio_poem_id=audio_poem_id,
                audio_voice_id=audio_voice_id,
            )
        except Exception:
            db.rollback()
            raise
