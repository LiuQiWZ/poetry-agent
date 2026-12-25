"""Pydantic schemas for admin push test, manual trigger, and status endpoints."""

from datetime import date, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class AdminPushTestRequest(BaseModel):
    """Request payload for sending a non-persistent Rich test poem push."""

    feishu_open_id: str = Field(..., min_length=1, max_length=100)
    sequence_no: int | None = Field(default=None, ge=1)


class AdminPushTestResponse(BaseModel):
    """Response from test push endpoint."""

    success: bool
    feishu_open_id: str
    sequence_no: int
    message_id: str | None = None
    error_message: str | None = None


class AdminPushTriggerRequest(BaseModel):
    """Request payload for manually triggering daily push scan."""

    feishu_open_id: str | None = Field(default=None, max_length=100)
    force: bool = False


class DeliveryOutcomeItem(BaseModel):
    """Serialized per-user trigger outcome."""

    feishu_open_id: str
    status: str
    reason: str
    poem_id: int | None = None
    sequence_no: int | None = None
    delivery_id: int | None = None


class AdminPushTriggerResponse(BaseModel):
    """Batch summary returned by manual trigger endpoint."""

    checked_users: int
    sent: int
    skipped: int
    failed: int
    uncertain: int
    outcomes: list[DeliveryOutcomeItem]


class DeliveryRecordItem(BaseModel):
    """Serialized DeliveryRecord row for admin inspection."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: int
    poem_id: int
    scheduled_date: date
    push_time: datetime | None
    status: str
    retry_count: int
    error_message: str | None
    created_at: datetime


class AdminPushStatusResponse(BaseModel):
    """Scheduler state and recent delivery records."""

    scheduler: dict[str, Any]
    recent_deliveries: list[DeliveryRecordItem]
