"""Pydantic schemas for user learning state and progress records."""

from datetime import date, datetime

from pydantic import BaseModel, ConfigDict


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
