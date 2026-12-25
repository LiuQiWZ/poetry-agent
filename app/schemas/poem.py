"""Pydantic schemas for poems, JSON import validation, and sequential learning."""

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator


class AnnotationItem(BaseModel):
    """Structured classical Chinese word annotation entry."""

    word: str = Field(..., min_length=1)
    classical_meaning: str = Field(..., min_length=1)
    meaning: str = Field(..., min_length=1)
    context: str = Field(..., min_length=1)
    allusion: str = ""

    @field_validator("word", "classical_meaning", "meaning", "context")
    @classmethod
    def strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Annotation field must not be blank")
        return cleaned


class BackgroundInfo(BaseModel):
    """Structured historical background with confidence level and source."""

    text: str = Field(..., min_length=1)
    confidence: str = Field(..., min_length=1)
    source: str = Field(..., min_length=1)

    @field_validator("text", "confidence", "source")
    @classmethod
    def strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Background field must not be blank")
        return cleaned


class PoemImportItem(BaseModel):
    """Validation schema for one poem entry in data/poems.json."""

    sequence_no: int = Field(..., ge=1)
    title: str = Field(..., min_length=1, max_length=100)
    author: str = Field(..., min_length=1, max_length=100)
    dynasty: str = Field(..., min_length=1, max_length=20)
    category: str = Field(..., min_length=1, max_length=50)
    content: list[str] = Field(..., min_length=1)
    translation: str = Field(..., min_length=1)
    annotations: list[AnnotationItem] = Field(..., min_length=1)
    background: BackgroundInfo
    appreciation: str = Field(..., min_length=1)
    source: str = Field(..., min_length=1)
    status: int = Field(default=1, ge=0, le=1)

    @field_validator("title", "author", "dynasty", "category", "translation", "appreciation", "source")
    @classmethod
    def strip_required_text(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Field must not be blank")
        return cleaned

    @field_validator("content")
    @classmethod
    def validate_content_lines(cls, lines: list[str]) -> list[str]:
        cleaned_lines = [line.strip() for line in lines if line.strip()]
        if len(cleaned_lines) != len(lines) or not cleaned_lines:
            raise ValueError("Poem content must contain non-empty lines")
        return cleaned_lines


class PoemImportRequest(BaseModel):
    """HTTP payload for importing poems via management endpoint."""

    poems: list[dict[str, Any]] = Field(..., min_length=1)
    update_existing: bool = False


class PoemImportResponse(BaseModel):
    """Summary returned after batch poem import."""

    total: int
    inserted: int
    updated: int
    skipped: int


class PoemSummary(BaseModel):
    """Compact poem representation for list views."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    sequence_no: int
    title: str
    author: str
    dynasty: str
    category: str
    status: int


class PoemDetail(BaseModel):
    """Full poem representation read from the database."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    sequence_no: int
    title: str
    author: str
    dynasty: str
    category: str
    content: str
    lines: list[str] = Field(default_factory=list)
    translation: str
    annotations: list[dict[str, Any]]
    background: str
    background_confidence: str
    background_source: str
    appreciation: str
    source: str
    status: int
    created_at: datetime
    updated_at: datetime

    @classmethod
    def from_orm_poem(cls, poem: Any) -> "PoemDetail":
        """Build PoemDetail with split lines from stored newline-delimited content."""
        return cls(
            id=poem.id,
            sequence_no=poem.sequence_no,
            title=poem.title,
            author=poem.author,
            dynasty=poem.dynasty,
            category=poem.category,
            content=poem.content,
            lines=poem.content.splitlines(),
            translation=poem.translation,
            annotations=poem.annotations,
            background=poem.background,
            background_confidence=poem.background_confidence,
            background_source=poem.background_source,
            appreciation=poem.appreciation,
            source=poem.source,
            status=poem.status,
            created_at=poem.created_at,
            updated_at=poem.updated_at,
        )


class PoemListResponse(BaseModel):
    """Paginated poem list payload."""

    total: int
    skip: int
    limit: int
    items: list[PoemSummary]


class TodayPoemResponse(BaseModel):
    """Current learning focus and next scheduled poem for an isolated user."""

    feishu_open_id: str
    next_sequence_no: int
    current_poem: PoemDetail | None = None
    next_poem: PoemDetail | None = None
