"""Business service coordinating PoetryAgent interactions and conversation history."""

from sqlalchemy.orm import Session

from app.agent.poetry_agent import PoetryAgent
from app.core.exceptions import ResourceNotFoundError
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.poem_repository import PoemRepository
from app.repositories.user_repository import UserRepository
from app.schemas.chat import ChatHistoryResponse, ChatResponse, ConversationItem


class ChatService:
    """Service layer exposing Stage 3 dialogue, explanation, appreciation, and quiz workflows."""

    def __init__(
        self,
        agent: PoetryAgent | None = None,
        poem_repo: PoemRepository | None = None,
        user_repo: UserRepository | None = None,
        conversation_repo: ConversationRepository | None = None,
    ) -> None:
        self.agent = agent or PoetryAgent()
        self.poem_repo = poem_repo or PoemRepository()
        self.user_repo = user_repo or UserRepository()
        self.conversation_repo = conversation_repo or ConversationRepository()

    def _validate_poem_override(self, db: Session, poem_id: int | None) -> None:
        if poem_id is None:
            return
        if self.poem_repo.get_by_id(db, poem_id) is None:
            raise ResourceNotFoundError("Poem not found", detail={"poem_id": poem_id})

    def ask(
        self,
        db: Session,
        *,
        feishu_open_id: str,
        message: str,
        poem_id: int | None = None,
    ) -> ChatResponse:
        """Handle unified user message via PoetryAgent."""
        self._validate_poem_override(db, poem_id)
        result = self.agent.handle_message(
            db,
            feishu_open_id=feishu_open_id,
            message=message,
            poem_id_override=poem_id,
        )
        return ChatResponse(
            feishu_open_id=feishu_open_id,
            reply=result.reply,
            intent=result.intent,
            used_llm=result.used_llm,
            poem_id=result.poem_id,
            poem_title=result.poem_title,
            model=result.model,
        )

    def explain(
        self,
        db: Session,
        *,
        feishu_open_id: str,
        target: str,
        poem_id: int | None = None,
    ) -> ChatResponse:
        """Explain a specific character, word, or line of the active poem."""
        self._validate_poem_override(db, poem_id)
        prompt_msg = f"请结合上下文解释：{target}"
        task_hint = (
            "请详细说明目标字词的古汉语含义及在当前诗句中的含义；"
            "若目标是整句或句号，请给出逐句白话解释并结合上下文分析，不得改写原文。"
        )
        result = self.agent.handle_message(
            db,
            feishu_open_id=feishu_open_id,
            message=prompt_msg,
            forced_intent="EXPLAIN",
            task_hint=task_hint,
            poem_id_override=poem_id,
        )
        return ChatResponse(
            feishu_open_id=feishu_open_id,
            reply=result.reply,
            intent=result.intent,
            used_llm=result.used_llm,
            poem_id=result.poem_id,
            poem_title=result.poem_title,
            model=result.model,
        )

    def appreciate(
        self,
        db: Session,
        *,
        feishu_open_id: str,
        aspect: str | None = None,
        poem_id: int | None = None,
    ) -> ChatResponse:
        """Generate literary appreciation grounded in the poem's knowledge-base entry."""
        self._validate_poem_override(db, poem_id)
        prompt_msg = (
            f"请从{aspect}角度赏析这首诗。" if aspect else "请赏析这首诗。"
        )
        task_hint = (
            "请结合主要意象、情感脉络、表达技巧与语言特点进行深度赏析，"
            "并严格区分确定史实与常见观点。"
        )
        result = self.agent.handle_message(
            db,
            feishu_open_id=feishu_open_id,
            message=prompt_msg,
            forced_intent="APPRECIATE",
            task_hint=task_hint,
            poem_id_override=poem_id,
        )
        return ChatResponse(
            feishu_open_id=feishu_open_id,
            reply=result.reply,
            intent=result.intent,
            used_llm=result.used_llm,
            poem_id=result.poem_id,
            poem_title=result.poem_title,
            model=result.model,
        )

    def quiz(
        self,
        db: Session,
        *,
        feishu_open_id: str,
        quiz_type: str = "fill_blank",
        poem_id: int | None = None,
    ) -> ChatResponse:
        """Generate a single recitation quiz question without revealing the answer."""
        self._validate_poem_override(db, poem_id)
        label_map = {
            "fill_blank": "诗句填空",
            "relay": "上下句接龙",
            "dictation": "全文默写",
            "meaning": "诗意理解问答",
        }
        label = label_map.get(quiz_type, quiz_type)
        prompt_msg = f"请出一道关于当前诗词的{label}题考考我。"
        task_hint = (
            f"请基于知识库原文生成一道“{label}”题。一次只出一道题，明确提示用户作答，"
            "严禁在本轮直接写出答案。"
        )
        result = self.agent.handle_message(
            db,
            feishu_open_id=feishu_open_id,
            message=prompt_msg,
            forced_intent="QUIZ",
            task_hint=task_hint,
            poem_id_override=poem_id,
            quiz_type=quiz_type,
        )
        return ChatResponse(
            feishu_open_id=feishu_open_id,
            reply=result.reply,
            intent=result.intent,
            used_llm=result.used_llm,
            poem_id=result.poem_id,
            poem_title=result.poem_title,
            model=result.model,
        )

    def get_history(
        self,
        db: Session,
        *,
        feishu_open_id: str,
        poem_id: int | None = None,
        skip: int = 0,
        limit: int = 50,
    ) -> ChatHistoryResponse:
        """Return user-isolated dialogue history."""
        user = self.user_repo.get_by_open_id(db, feishu_open_id)
        if user is None:
            return ChatHistoryResponse(feishu_open_id=feishu_open_id, total=0, items=[])

        rows, total = self.conversation_repo.list_history(
            db, user.id, poem_id=poem_id, skip=skip, limit=limit
        )
        return ChatHistoryResponse(
            feishu_open_id=feishu_open_id,
            total=total,
            items=[ConversationItem.model_validate(row) for row in rows],
        )
