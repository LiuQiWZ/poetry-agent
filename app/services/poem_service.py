"""Business services for poem queries, JSON knowledge-base import, and sequential progression."""

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from pydantic import ValidationError
from sqlalchemy.orm import Session

from app.core.exceptions import AppException, ResourceNotFoundError
from app.core.logger import get_logger
from app.models.poem import Poem
from app.models.user import User
from app.repositories.learning_repository import LearningRepository
from app.repositories.poem_repository import PoemRepository
from app.repositories.user_repository import UserRepository
from app.schemas.poem import (
    PoemDetail,
    PoemImportItem,
    PoemImportResponse,
    PoemListResponse,
    PoemSummary,
    TodayPoemResponse,
)

logger = get_logger(__name__)


class PoemService:
    """Coordinates poem retrieval, validated batch import, and user-isolated sequence selection."""

    def __init__(
        self,
        poem_repo: PoemRepository | None = None,
        user_repo: UserRepository | None = None,
        learning_repo: LearningRepository | None = None,
    ) -> None:
        self.poem_repo = poem_repo or PoemRepository()
        self.user_repo = user_repo or UserRepository()
        self.learning_repo = learning_repo or LearningRepository()

    def list_poems(
        self,
        db: Session,
        *,
        skip: int = 0,
        limit: int = 50,
        category: str | None = None,
        author: str | None = None,
        q: str | None = None,
    ) -> PoemListResponse:
        """Return paginated active poems ordered by fixed sequence_no."""
        items, total = self.poem_repo.list_poems(
            db,
            skip=skip,
            limit=limit,
            category=category,
            author=author,
            q=q,
            active_only=True,
        )
        return PoemListResponse(
            total=total,
            skip=skip,
            limit=limit,
            items=[PoemSummary.model_validate(item) for item in items],
        )

    def get_poem_detail(self, db: Session, poem_id: int) -> PoemDetail:
        """Return poem detail by ID or raise ResourceNotFoundError."""
        poem = self.poem_repo.get_by_id(db, poem_id)
        if poem is None:
            raise ResourceNotFoundError(
                "Poem not found",
                detail={"poem_id": poem_id},
            )
        return PoemDetail.from_orm_poem(poem)

    def get_poem_by_sequence(self, db: Session, sequence_no: int) -> PoemDetail:
        """Return poem detail by sequence_no or raise ResourceNotFoundError."""
        poem = self.poem_repo.get_by_sequence_no(db, sequence_no)
        if poem is None:
            raise ResourceNotFoundError(
                "Poem not found for sequence_no",
                detail={"sequence_no": sequence_no},
            )
        return PoemDetail.from_orm_poem(poem)

    def _validate_import_items(self, raw_items: list[dict[str, Any]]) -> list[PoemImportItem]:
        """Validate every JSON poem item strictly before touching the database."""
        if not raw_items:
            raise AppException(
                "Import payload must contain at least one poem",
                status_code=422,
                error_code="INVALID_IMPORT_DATA",
            )

        validated: list[PoemImportItem] = []
        seen_sequences: set[int] = set()

        for index, raw in enumerate(raw_items):
            try:
                item = PoemImportItem.model_validate(raw)
            except ValidationError as exc:
                raise AppException(
                    f"Poem item at index {index} failed validation",
                    status_code=422,
                    error_code="INVALID_IMPORT_DATA",
                    detail={"index": index, "errors": exc.errors()},
                ) from exc

            if item.sequence_no in seen_sequences:
                raise AppException(
                    f"Duplicate sequence_no {item.sequence_no} in import batch",
                    status_code=422,
                    error_code="DUPLICATE_SEQUENCE_NO",
                    detail={"sequence_no": item.sequence_no, "index": index},
                )
            seen_sequences.add(item.sequence_no)
            validated.append(item)

        return validated

    @staticmethod
    def _to_db_fields(item: PoemImportItem) -> dict[str, Any]:
        """Map validated PoemImportItem to Poem ORM column values."""
        return {
            "sequence_no": item.sequence_no,
            "title": item.title,
            "author": item.author,
            "dynasty": item.dynasty,
            "category": item.category,
            "content": "\n".join(item.content),
            "translation": item.translation,
            "annotations": [ann.model_dump() for ann in item.annotations],
            "background": item.background.text,
            "background_confidence": item.background.confidence,
            "background_source": item.background.source,
            "appreciation": item.appreciation,
            "source": item.source,
            "status": item.status,
        }

    def import_poems(
        self,
        db: Session,
        raw_items: list[dict[str, Any]],
        *,
        update_existing: bool = False,
    ) -> PoemImportResponse:
        """Import poems inside a transaction; skip existing by default or update with flag."""
        validated = self._validate_import_items(raw_items)
        inserted = 0
        updated = 0
        skipped = 0

        try:
            for item in validated:
                fields = self._to_db_fields(item)
                existing = self.poem_repo.get_by_sequence_no(db, item.sequence_no)

                if existing is None:
                    self.poem_repo.create(db, fields)
                    inserted += 1
                    continue

                if not update_existing:
                    skipped += 1
                    continue

                if existing.content != fields["content"]:
                    logger.warning(
                        "Poem content changed during --update for sequence_no=%s (%s)",
                        item.sequence_no,
                        item.title,
                    )
                update_fields = {k: v for k, v in fields.items() if k != "sequence_no"}
                self.poem_repo.update_fields(db, existing, update_fields)
                updated += 1

            db.commit()
        except Exception:
            db.rollback()
            raise

        logger.info(
            "Poem import completed: total=%d inserted=%d updated=%d skipped=%d",
            len(validated),
            inserted,
            updated,
            skipped,
        )
        return PoemImportResponse(
            total=len(validated),
            inserted=inserted,
            updated=updated,
            skipped=skipped,
        )

    def get_today_poem_for_user(
        self, db: Session, feishu_open_id: str
    ) -> TodayPoemResponse:
        """Return user's current active poem and next scheduled poem without mutating progress."""
        user, created = self.user_repo.get_or_create_by_open_id(db, feishu_open_id)
        if created:
            db.commit()
            db.refresh(user)

        current_poem: Poem | None = None
        if user.current_poem_id is not None:
            current_poem = self.poem_repo.get_by_id(db, user.current_poem_id)

        next_poem = self.poem_repo.get_next_active_from_sequence(db, user.next_sequence_no)

        return TodayPoemResponse(
            feishu_open_id=user.feishu_open_id,
            next_sequence_no=user.next_sequence_no,
            current_poem=PoemDetail.from_orm_poem(current_poem) if current_poem else None,
            next_poem=PoemDetail.from_orm_poem(next_poem) if next_poem else None,
        )

    def preview_next_poem_for_user(
        self, db: Session, feishu_open_id: str
    ) -> PoemDetail:
        """Preview the next scheduled poem for a user without advancing next_sequence_no."""
        user, created = self.user_repo.get_or_create_by_open_id(db, feishu_open_id)
        if created:
            db.commit()

        next_poem = self.poem_repo.get_next_active_from_sequence(db, user.next_sequence_no)
        if next_poem is None:
            raise ResourceNotFoundError(
                "No upcoming poem available",
                detail={"next_sequence_no": user.next_sequence_no},
            )
        return PoemDetail.from_orm_poem(next_poem)

    def advance_user_to_next_poem(self, db: Session, feishu_open_id: str) -> User:
        """Record study of the next poem and advance user's next_sequence_no atomically."""
        try:
            user, _ = self.user_repo.get_or_create_by_open_id(db, feishu_open_id)
            next_poem = self.poem_repo.get_next_active_from_sequence(
                db, user.next_sequence_no
            )
            if next_poem is None:
                raise ResourceNotFoundError(
                    "No upcoming poem available to advance",
                    detail={"next_sequence_no": user.next_sequence_no},
                )

            local_date = datetime.now(ZoneInfo(user.timezone)).date()
            self.learning_repo.create_or_get(
                db,
                user_id=user.id,
                poem_id=next_poem.id,
                study_date=local_date,
                study_status="LEARNING",
            )
            self.user_repo.update_progress(
                db,
                user,
                current_poem_id=next_poem.id,
                next_sequence_no=next_poem.sequence_no + 1,
            )
            db.commit()
            db.refresh(user)
            return user
        except Exception:
            db.rollback()
            raise
