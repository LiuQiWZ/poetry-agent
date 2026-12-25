"""Pydantic schemas for AI chat, explanation, appreciation, quiz, and history endpoints."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator


class _BaseChatRequest(BaseModel):
    """Common user-identification and optional poem override fields."""

    feishu_open_id: str | None = Field(default=None, max_length=100)
    poem_id: int | None = Field(default=None, ge=1)


class ChatAskRequest(_BaseChatRequest):
    """Request body for unified natural-language Q&A or command input."""

    message: str = Field(..., min_length=1, max_length=2000)

    @field_validator("message")
    @classmethod
    def strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("message must not be blank")
        return cleaned


class ChatExplainRequest(_BaseChatRequest):
    """Request body for explaining a character, word, or poem line."""

    target: str = Field(..., min_length=1, max_length=500)

    @field_validator("target")
    @classmethod
    def strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("target must not be blank")
        return cleaned


class ChatAppreciateRequest(_BaseChatRequest):
    """Request body for literary appreciation analysis."""

    aspect: str | None = Field(default=None, max_length=500)


class ChatQuizRequest(_BaseChatRequest):
    """Request body for generating a single memorization quiz question."""

    quiz_type: str = Field(
        default="fill_blank",
        pattern="^(fill_blank|relay|dictation|meaning)$",
    )


class ChatResponse(BaseModel):
    """Response payload returned by chat endpoints."""

    feishu_open_id: str
    reply: str
    intent: str
    used_llm: bool
    poem_id: int | None = None
    poem_title: str | None = None
    model: str = ""


class ConversationItem(BaseModel):
    """Serialized conversation turn."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    poem_id: int | None
    role: str
    content: str
    created_at: datetime


class ChatHistoryResponse(BaseModel):
    """User-isolated conversation history response."""

    feishu_open_id: str
    total: int
    items: list[ConversationItem]
