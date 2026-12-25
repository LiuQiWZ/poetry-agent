"""SQLAlchemy engine, session factory, and SQLite PRAGMA configuration."""

from collections.abc import Generator
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings
from app.core.constants import SQLITE_BUSY_TIMEOUT_MS


def _ensure_sqlite_directory(database_url: str) -> bool:
    """Create parent directory for file-backed SQLite URLs; return whether DB is in-memory."""
    url = make_url(database_url)
    if not url.drivername.startswith("sqlite"):
        return False

    db_path = url.database
    if not db_path or db_path == ":memory:":
        return True

    Path(db_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)
    return False


def create_db_engine(database_url: str, *, echo: bool = False) -> Engine:
    """Create a configured SQLAlchemy engine with SQLite concurrency pragmas."""
    is_memory_sqlite = _ensure_sqlite_directory(database_url)
    is_sqlite = make_url(database_url).drivername.startswith("sqlite")

    connect_args = {"check_same_thread": False} if is_sqlite else {}
    engine = create_engine(
        database_url,
        echo=echo,
        connect_args=connect_args,
        pool_pre_ping=True,
    )

    if is_sqlite:
        @event.listens_for(engine, "connect")
        def _configure_sqlite_connection(dbapi_connection: Any, _: Any) -> None:
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.execute(f"PRAGMA busy_timeout={SQLITE_BUSY_TIMEOUT_MS};")
            if not is_memory_sqlite:
                cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.close()

    return engine


_settings = get_settings()
engine = create_db_engine(_settings.database_url, echo=False)
SessionLocal = sessionmaker(
    bind=engine,
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


def get_db() -> Generator[Session, None, None]:
    """Yield a scoped SQLAlchemy session per request."""
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def check_database_health(db: Session) -> dict[str, Any]:
    """Verify database connectivity and report active SQLite pragmas."""
    db.execute(text("SELECT 1"))
    dialect = db.bind.dialect.name if db.bind is not None else "unknown"
    details: dict[str, Any] = {"status": "ok", "dialect": dialect}

    if dialect == "sqlite":
        journal_mode = db.execute(text("PRAGMA journal_mode;")).scalar()
        foreign_keys = db.execute(text("PRAGMA foreign_keys;")).scalar()
        details["journal_mode"] = str(journal_mode)
        details["foreign_keys"] = bool(foreign_keys)

    return details
