"""Database initialization utilities and CLI entry point."""

from sqlalchemy import Engine, text

import app.models  # noqa: F401  # Register all ORM tables on Base.metadata
from app.core.logger import get_logger, setup_logging
from app.database.base import Base
from app.database.connection import engine

logger = get_logger(__name__)


def init_db(target_engine: Engine | None = None) -> None:
    """Create configured metadata tables and verify database connectivity."""
    db_engine = target_engine or engine
    Base.metadata.create_all(bind=db_engine)
    with db_engine.connect() as conn:
        conn.execute(text("SELECT 1"))
    logger.info("Database initialized successfully (%s)", db_engine.dialect.name)


if __name__ == "__main__":
    setup_logging()
    init_db()
