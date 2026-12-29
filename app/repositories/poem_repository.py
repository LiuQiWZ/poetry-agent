"""Repository for Poem database queries and mutations."""

from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.models.poem import Poem


def _normalize_topic_keyword(raw_topic: str) -> str:
    cleaned = raw_topic.strip()
    for suffix in ("专题学习", "专题赏析", "专题", "主题"):
        if cleaned.endswith(suffix) and len(cleaned) > len(suffix):
            cleaned = cleaned[: -len(suffix)].strip()
    if cleaned.endswith("诗") and len(cleaned) >= 3:
        cleaned = cleaned[:-1].strip()
    return cleaned


class PoemRepository:
    """Data access helpers for the poem table."""

    def list_poems(
        self,
        db: Session,
        *,
        skip: int = 0,
        limit: int = 50,
        category: str | None = None,
        author: str | None = None,
        q: str | None = None,
        active_only: bool = True,
    ) -> tuple[list[Poem], int]:
        """Return paginated poems ordered by sequence_no along with total count."""
        filters = []
        if active_only:
            filters.append(Poem.status == 1)
        if category:
            filters.append(Poem.category == category)
        if author:
            filters.append(Poem.author == author)
        if q and q.strip():
            kw = f"%{q.strip()}%"
            filters.append(
                or_(
                    Poem.title.ilike(kw),
                    Poem.author.ilike(kw),
                    Poem.category.ilike(kw),
                    Poem.content.ilike(kw),
                    Poem.translation.ilike(kw),
                    Poem.background.ilike(kw),
                    Poem.appreciation.ilike(kw),
                )
            )

        count_stmt = select(func.count()).select_from(Poem).where(*filters)
        total = int(db.execute(count_stmt).scalar_one())

        list_stmt = (
            select(Poem)
            .where(*filters)
            .order_by(Poem.sequence_no.asc())
            .offset(skip)
            .limit(limit)
        )
        items = list(db.scalars(list_stmt).all())
        return items, total

    def get_by_id(self, db: Session, poem_id: int) -> Poem | None:
        """Fetch a single poem by primary key."""
        return db.get(Poem, poem_id)

    def get_by_sequence_no(
        self, db: Session, sequence_no: int, *, active_only: bool = False
    ) -> Poem | None:
        """Fetch a poem by its fixed sequence number."""
        stmt = select(Poem).where(Poem.sequence_no == sequence_no)
        if active_only:
            stmt = stmt.where(Poem.status == 1)
        return db.scalar(stmt)

    def get_by_title(self, db: Session, title: str) -> Poem | None:
        """Fetch an active poem matching the exact title."""
        stmt = select(Poem).where(Poem.title == title, Poem.status == 1)
        return db.scalar(stmt)

    def get_by_titles(
        self, db: Session, titles: list[str]
    ) -> tuple[list[Poem], list[str]]:
        """Fetch multiple active poems by title (exact first, then partial fallback)."""
        found: list[Poem] = []
        seen_ids: set[int] = set()
        missing: list[str] = []

        for raw in titles:
            clean = raw.strip().strip("《》")
            if not clean:
                continue
            poem = self.get_by_title(db, clean)
            if poem is None:
                stmt = (
                    select(Poem)
                    .where(Poem.status == 1, Poem.title.ilike(f"%{clean}%"))
                    .order_by(Poem.sequence_no.asc())
                    .limit(1)
                )
                poem = db.scalar(stmt)
            if poem is None:
                missing.append(clean)
            elif poem.id not in seen_ids:
                found.append(poem)
                seen_ids.add(poem.id)
        return found, missing

    def search_poems(
        self,
        db: Session,
        *,
        query: str | None = None,
        author: str | None = None,
        category: str | None = None,
        limit: int = 12,
    ) -> list[Poem]:
        """Search active poems by poet, category, or thematic keyword across KB fields."""
        filters = [Poem.status == 1]
        if author and author.strip():
            filters.append(Poem.author.ilike(f"%{author.strip()}%"))
        if category and category.strip():
            filters.append(Poem.category.ilike(f"%{category.strip()}%"))
        if query and query.strip():
            norm_kw = _normalize_topic_keyword(query)
            kw = f"%{norm_kw or query.strip()}%"
            filters.append(
                or_(
                    Poem.title.ilike(kw),
                    Poem.author.ilike(kw),
                    Poem.category.ilike(kw),
                    Poem.content.ilike(kw),
                    Poem.translation.ilike(kw),
                    Poem.background.ilike(kw),
                    Poem.appreciation.ilike(kw),
                )
            )
        stmt = (
            select(Poem)
            .where(*filters)
            .order_by(Poem.sequence_no.asc())
            .limit(max(1, min(limit, 30)))
        )
        return list(db.scalars(stmt).all())

    def get_next_active_from_sequence(
        self, db: Session, sequence_no: int
    ) -> Poem | None:
        """Fetch the next active poem with sequence_no >= the given number."""
        stmt = (
            select(Poem)
            .where(Poem.status == 1, Poem.sequence_no >= sequence_no)
            .order_by(Poem.sequence_no.asc())
            .limit(1)
        )
        return db.scalar(stmt)

    def list_active_from_sequence(
        self, db: Session, sequence_no: int, *, limit: int = 1
    ) -> list[Poem]:
        """Fetch up to `limit` active poems starting from `sequence_no` in order."""
        stmt = (
            select(Poem)
            .where(Poem.status == 1, Poem.sequence_no >= sequence_no)
            .order_by(Poem.sequence_no.asc())
            .limit(max(1, limit))
        )
        return list(db.scalars(stmt).all())

    def get_max_active_sequence_no(self, db: Session) -> int:
        """Return the highest active sequence_no in the knowledge base (0 if empty)."""
        stmt = select(func.max(Poem.sequence_no)).where(Poem.status == 1)
        value = db.execute(stmt).scalar_one()
        return int(value) if value is not None else 0

    def create(self, db: Session, values: dict[str, Any]) -> Poem:
        """Insert a new poem row and flush without committing."""
        poem = Poem(**values)
        db.add(poem)
        db.flush()
        return poem

    def update_fields(self, db: Session, poem: Poem, values: dict[str, Any]) -> Poem:
        """Update poem attributes in place and flush without committing."""
        for key, value in values.items():
            setattr(poem, key, value)
        db.flush()
        return poem
