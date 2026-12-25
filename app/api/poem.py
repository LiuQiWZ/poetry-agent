"""HTTP endpoints for poem queries, sequential lookup, and admin import."""

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.api.deps import require_admin_token, resolve_user_open_id
from app.database.connection import get_db
from app.schemas.poem import (
    PoemDetail,
    PoemImportRequest,
    PoemImportResponse,
    PoemListResponse,
    TodayPoemResponse,
)
from app.services.poem_service import PoemService

router = APIRouter(prefix="/poems", tags=["poems"])
_poem_service = PoemService()


@router.get("", response_model=PoemListResponse, summary="List active poems in fixed order")
def list_poems(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    category: str | None = Query(default=None),
    author: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> PoemListResponse:
    """Return paginated active poems ordered by sequence_no."""
    return _poem_service.list_poems(
        db, skip=skip, limit=limit, category=category, author=author
    )


@router.get("/today", response_model=TodayPoemResponse, summary="Get user's current and next poem")
def get_today_poem(
    user_open_id: str = Depends(resolve_user_open_id),
    db: Session = Depends(get_db),
) -> TodayPoemResponse:
    """Return the user's current focus poem and next scheduled poem."""
    return _poem_service.get_today_poem_for_user(db, user_open_id)


@router.get(
    "/sequence/{sequence_no}",
    response_model=PoemDetail,
    summary="Get poem detail by fixed sequence number",
)
def get_poem_by_sequence(
    sequence_no: int,
    db: Session = Depends(get_db),
) -> PoemDetail:
    """Fetch a single poem by its sequence_no."""
    return _poem_service.get_poem_by_sequence(db, sequence_no)


@router.get("/{poem_id}", response_model=PoemDetail, summary="Get poem detail by ID")
def get_poem_detail(
    poem_id: int,
    db: Session = Depends(get_db),
) -> PoemDetail:
    """Fetch a single poem by primary key ID."""
    return _poem_service.get_poem_detail(db, poem_id)


@router.post(
    "/import",
    response_model=PoemImportResponse,
    dependencies=[Depends(require_admin_token)],
    summary="Batch import poems from JSON payload (admin)",
)
def import_poems(
    payload: PoemImportRequest,
    db: Session = Depends(get_db),
) -> PoemImportResponse:
    """Validate and import poems into the knowledge base inside a single transaction."""
    return _poem_service.import_poems(
        db,
        payload.poems,
        update_existing=payload.update_existing,
    )
