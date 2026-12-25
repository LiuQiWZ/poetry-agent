"""Pydantic schemas for user learning state and progress records."""

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, Field


class UserSummary(BaseModel):
    """Serialized user progress metadata."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    feishu_open_id: str
    nickname: str | None
    current_poem_id: int | None
    next_sequence_no: int
    timezone: str
    push_enabled: bool
    push_time: str


class LearningRecordSummary(BaseModel):
    """Serialized learning record for one user and poem."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    poem_id: int
    study_date: date
    study_status: str
    memorized: bool
    mastery_level: int
    question_count: int
    completed_at: datetime | None
    created_at: datetime


class LearningActionRequest(BaseModel):
    """Request body for starting or completing study on a poem."""

    feishu_open_id: str | None = Field(default=None, max_length=100)
    poem_id: int | None = Field(default=None, ge=1)


class MemorizeResultRequest(BaseModel):
    """Request body for recording memorization test outcome."""

    feishu_open_id: str | None = Field(default=None, max_length=100)
    poem_id: int | None = Field(default=None, ge=1)
    memorized: bool = True
    mastery_level: int | None = Field(default=None, ge=0, le=5)


class LearningProgressResponse(BaseModel):
    """Comprehensive user learning progress and review statistics."""

    feishu_open_id: str
    current_poem_id: int | None = None
    current_poem_title: str | None = None
    next_sequence_no: int
    total_poems: int
    studied_count: int
    completed_count: int
    memorized_count: int
    pending_review_count: int
    due_review_count: int
    push_enabled: bool
    push_time: str
    timezone: str


class LearningHistoryItem(BaseModel):
    """Single learning history record enriched with poem metadata."""

    id: int
    poem_id: int
    sequence_no: int
    title: str
    author: str
    study_date: date
    study_status: str
    memorized: bool
    mastery_level: int
    question_count: int
    completed_at: datetime | None


class LearningHistoryResponse(BaseModel):
    """Paginated/listed user learning history."""

    feishu_open_id: str
    total: int
    items: list[LearningHistoryItem]


class ReviewItem(BaseModel):
    """Pending spaced-repetition review entry."""

    review_id: int
    poem_id: int
    sequence_no: int
    title: str
    author: str
    review_date: date
    review_status: str
    is_due: bool


class ReviewListResponse(BaseModel):
    """Pending review list for a user."""

    feishu_open_id: str
    total: int
    items: list[ReviewItem]
