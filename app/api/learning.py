"""HTTP endpoints for learning progress, history, review tasks, and memorization updates."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import resolve_user_open_id
from app.database.connection import get_db
from app.schemas.learning import (
    LearningActionRequest,
    LearningHistoryResponse,
    LearningProgressResponse,
    LearningRecordSummary,
    MemorizeResultRequest,
    ReviewListResponse,
    WeeklyReportResponse,
)
from app.services.learning_service import LearningService

router = APIRouter(prefix="/learning", tags=["learning"])


def get_learning_service() -> LearningService:
    """Provide LearningService instance (overridable in tests)."""
    return LearningService()


def _effective_open_id(body_open_id: str | None, header_open_id: str) -> str:
    if body_open_id and body_open_id.strip():
        return body_open_id.strip()
    return header_open_id


@router.get("/progress", response_model=LearningProgressResponse, summary="Get user learning statistics")
def get_learning_progress(
    open_id: str = Depends(resolve_user_open_id),
    db: Session = Depends(get_db),
    service: LearningService = Depends(get_learning_service),
) -> LearningProgressResponse:
    """Return user-isolated learning progress and review statistics."""
    return service.get_progress_summary(db, open_id)


@router.get("/history", response_model=LearningHistoryResponse, summary="Get user learning history")
def get_learning_history(
    open_id: str = Depends(resolve_user_open_id),
    db: Session = Depends(get_db),
    service: LearningService = Depends(get_learning_service),
) -> LearningHistoryResponse:
    """Return user-isolated learning history with poem details."""
    return service.get_history_with_poems(db, open_id)


@router.get("/reviews", response_model=ReviewListResponse, summary="Get pending spaced-repetition reviews")
def get_review_list(
    due_only: bool = Query(default=False),
    open_id: str = Depends(resolve_user_open_id),
    db: Session = Depends(get_db),
    service: LearningService = Depends(get_learning_service),
) -> ReviewListResponse:
    """Return user-isolated pending review list."""
    return service.get_reviews(db, open_id, due_only=due_only)


@router.get("/weekly-report", response_model=WeeklyReportResponse, summary="Get weekly learning report")
def get_weekly_report(
    open_id: str = Depends(resolve_user_open_id),
    db: Session = Depends(get_db),
    service: LearningService = Depends(get_learning_service),
) -> WeeklyReportResponse:
    """Return user-isolated weekly study, quiz pass rate, streak, and review summary."""
    return service.get_weekly_report(db, open_id)


@router.post("/start", response_model=LearningRecordSummary, summary="Start learning a poem")
def start_learning(
    payload: LearningActionRequest,
    header_open_id: str = Depends(resolve_user_open_id),
    db: Session = Depends(get_db),
    service: LearningService = Depends(get_learning_service),
) -> LearningRecordSummary:
    """Start studying the requested or current poem."""
    open_id = _effective_open_id(payload.feishu_open_id, header_open_id)
    return service.start_learning(db, feishu_open_id=open_id, poem_id=payload.poem_id)


@router.post("/complete", response_model=LearningRecordSummary, summary="Complete learning and schedule review")
def complete_learning(
    payload: LearningActionRequest,
    header_open_id: str = Depends(resolve_user_open_id),
    db: Session = Depends(get_db),
    service: LearningService = Depends(get_learning_service),
) -> LearningRecordSummary:
    """Mark a poem completed and schedule spaced review."""
    open_id = _effective_open_id(payload.feishu_open_id, header_open_id)
    return service.complete_learning(db, feishu_open_id=open_id, poem_id=payload.poem_id)


@router.post("/memorize", response_model=LearningRecordSummary, summary="Record memorization outcome")
def update_memorization(
    payload: MemorizeResultRequest,
    header_open_id: str = Depends(resolve_user_open_id),
    db: Session = Depends(get_db),
    service: LearningService = Depends(get_learning_service),
) -> LearningRecordSummary:
    """Update memorization flag, mastery level, and next review schedule."""
    open_id = _effective_open_id(payload.feishu_open_id, header_open_id)
    return service.submit_memorize_result(
        db,
        feishu_open_id=open_id,
        poem_id=payload.poem_id,
        memorized=payload.memorized,
        mastery_level=payload.mastery_level,
    )
