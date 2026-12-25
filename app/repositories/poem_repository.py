"""Repository for Poem database queries and mutations."""

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.models.poem import Poem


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
