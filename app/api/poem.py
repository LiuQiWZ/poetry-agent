"""HTTP endpoints for poem queries, sequential lookup, and admin import."""

from fastapi import APIRouter, Depends, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.api.deps import require_admin_token, resolve_user_open_id
from app.core.exceptions import AppException, ResourceNotFoundError
from app.database.connection import get_db
from app.integrations.tts.base import TTSClientError
from app.schemas.poem import (
    PoemDetail,
    PoemImportRequest,
    PoemImportResponse,
    PoemListResponse,
    TodayPoemResponse,
)
from app.services.poem_service import PoemService
from app.services.tts_service import TTSService

router = APIRouter(prefix="/poems", tags=["poems"])
_poem_service = PoemService()


def get_tts_service() -> TTSService:
    """Provide TTSService instance (overridable in tests)."""
    return TTSService()


@router.get("", response_model=PoemListResponse, summary="List active poems in fixed order")
def list_poems(
    skip: int = Query(default=0, ge=0),
    limit: int = Query(default=50, ge=1, le=200),
    category: str | None = Query(default=None),
    author: str | None = Query(default=None),
    q: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> PoemListResponse:
    """Return paginated active poems ordered by sequence_no."""
    return _poem_service.list_poems(
        db, skip=skip, limit=limit, category=category, author=author, q=q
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


@router.get("/{poem_id}/audio", summary="Synthesize or fetch cached recitation audio for a poem")
def get_poem_audio(
    poem_id: int,
    voice_id: str | None = Query(default=None),
    prefer_opus: bool = Query(default=True),
    db: Session = Depends(get_db),
    tts_service: TTSService = Depends(get_tts_service),
) -> Response:
    """Return OPUS (or WAV fallback) recitation audio generated from canonical KB text."""
    poem = _poem_service.poem_repo.get_by_id(db, poem_id)
    if poem is None:
        raise ResourceNotFoundError("Poem not found", detail={"poem_id": poem_id})
    try:
        audio = tts_service.get_or_synthesize_poem_audio(
            poem, voice_id=voice_id, prefer_opus=prefer_opus
        )
    except TTSClientError as exc:
        raise AppException(
            f"TTS synthesis failed: {exc}",
            status_code=502,
            error_code="TTS_SYNTHESIS_FAILED",
        ) from exc

    media_type = "audio/ogg" if audio.audio_format == "opus" else "audio/wav"
    return Response(
        content=audio.audio_bytes,
        media_type=media_type,
        headers={
            "X-Poem-Id": str(poem.id),
            "X-Audio-Format": audio.audio_format,
            "X-Cache-Hit": "true" if audio.cache_hit else "false",
        },
    )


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
