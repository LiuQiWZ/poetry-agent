"""HTTP endpoints for AI chat, explanation, appreciation, quiz generation, and history."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import resolve_user_open_id
from app.database.connection import get_db
from app.schemas.chat import (
    ChatAppreciateRequest,
    ChatAskRequest,
    ChatExplainRequest,
    ChatHistoryResponse,
    ChatQuizRequest,
    ChatResponse,
)
from app.services.chat_service import ChatService

router = APIRouter(prefix="/chat", tags=["chat"])


def get_chat_service() -> ChatService:
    """Provide ChatService instance (overridable in tests)."""
    return ChatService()


def _effective_open_id(body_open_id: str | None, resolved_open_id: str) -> str:
    if body_open_id and body_open_id.strip():
        return body_open_id.strip()
    return resolved_open_id


@router.post("/ask", response_model=ChatResponse, summary="Unified AI Q&A and command endpoint")
def ask_question(
    payload: ChatAskRequest,
    header_open_id: str = Depends(resolve_user_open_id),
    db: Session = Depends(get_db),
    chat_service: ChatService = Depends(get_chat_service),
) -> ChatResponse:
    """Handle natural-language questions or deterministic learning commands."""
    open_id = _effective_open_id(payload.feishu_open_id, header_open_id)
    return chat_service.ask(
        db,
        feishu_open_id=open_id,
        message=payload.message,
        poem_id=payload.poem_id,
    )


@router.post("/explain", response_model=ChatResponse, summary="Explain a character, word, or line")
def explain_target(
    payload: ChatExplainRequest,
    header_open_id: str = Depends(resolve_user_open_id),
    db: Session = Depends(get_db),
    chat_service: ChatService = Depends(get_chat_service),
) -> ChatResponse:
    """Explain a specific character, phrase, or line in the context of the current poem."""
    open_id = _effective_open_id(payload.feishu_open_id, header_open_id)
    return chat_service.explain(
        db,
        feishu_open_id=open_id,
        target=payload.target,
        poem_id=payload.poem_id,
    )


@router.post("/appreciate", response_model=ChatResponse, summary="Deep literary appreciation")
def appreciate_poem(
    payload: ChatAppreciateRequest,
    header_open_id: str = Depends(resolve_user_open_id),
    db: Session = Depends(get_db),
    chat_service: ChatService = Depends(get_chat_service),
) -> ChatResponse:
    """Provide literary appreciation for the current or specified poem."""
    open_id = _effective_open_id(payload.feishu_open_id, header_open_id)
    return chat_service.appreciate(
        db,
        feishu_open_id=open_id,
        aspect=payload.aspect,
        poem_id=payload.poem_id,
    )


@router.post("/quiz", response_model=ChatResponse, summary="Generate one recitation quiz question")
def generate_quiz(
    payload: ChatQuizRequest,
    header_open_id: str = Depends(resolve_user_open_id),
    db: Session = Depends(get_db),
    chat_service: ChatService = Depends(get_chat_service),
) -> ChatResponse:
    """Generate a single memorization question for the current or specified poem."""
    open_id = _effective_open_id(payload.feishu_open_id, header_open_id)
    return chat_service.quiz(
        db,
        feishu_open_id=open_id,
        quiz_type=payload.quiz_type,
        poem_id=payload.poem_id,
    )


@router.get("/history", response_model=ChatHistoryResponse, summary="Get user conversation history")
def get_chat_history(
    poem_id: int | None = Query(default=None, ge=1),
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    open_id: str = Depends(resolve_user_open_id),
    db: Session = Depends(get_db),
    chat_service: ChatService = Depends(get_chat_service),
) -> ChatHistoryResponse:
    """Return user-isolated conversation history."""
    return chat_service.get_history(
        db,
        feishu_open_id=open_id,
        poem_id=poem_id,
        skip=skip,
        limit=limit,
    )
