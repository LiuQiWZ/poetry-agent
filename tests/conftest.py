"""Shared pytest fixtures for Poetry Agent tests."""

from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings
from app.database.connection import create_db_engine
from app.database.init_db import init_db
from app.main import create_app


@pytest.fixture
def temp_db_url(tmp_path: Path) -> str:
    """Provide an isolated file-backed SQLite URL per test."""
    return f"sqlite:///{tmp_path / 'test_poetry_agent.db'}"


@pytest.fixture
def test_settings(tmp_path: Path, temp_db_url: str) -> Settings:
    """Build test Settings isolated from local .env secrets."""
    return Settings(
        _env_file=None,
        app_name="poetry-agent-test",
        app_env="test",
        app_debug=False,
        app_timezone="Asia/Singapore",
        database_url=temp_db_url,
        admin_api_token="test-admin-token",
        feishu_bot_enabled=False,
        scheduler_enabled=False,
        scheduler_lock_file=str(tmp_path / "scheduler.lock"),
        log_file=str(tmp_path / "logs" / "test.log"),
        log_level="INFO",
    )


@pytest.fixture
def db_session(temp_db_url: str) -> Generator[Session, None, None]:
    """Provide an isolated initialized SQLAlchemy Session per test."""
    test_engine = create_db_engine(temp_db_url)
    TestingSessionLocal = sessionmaker(
        bind=test_engine,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )
    init_db(test_engine)

    db = TestingSessionLocal()
    try:
        yield db
    finally:
        db.close()
        test_engine.dispose()


@pytest.fixture
def client(test_settings: Settings) -> Generator[TestClient, None, None]:
    """Create a FastAPI TestClient wired to an isolated temporary SQLite database."""
    from app.core.config import get_settings
    from app.database.connection import get_db

    test_engine = create_db_engine(test_settings.database_url)
    TestingSessionLocal = sessionmaker(
        bind=test_engine,
        autocommit=False,
        autoflush=False,
        expire_on_commit=False,
    )
    init_db(test_engine)

    app = create_app(test_settings)

    def override_get_settings() -> Settings:
        return test_settings

    def override_get_db() -> Generator[Session, None, None]:
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_settings] = override_get_settings
    app.dependency_overrides[get_db] = override_get_db

    with TestClient(app) as test_client:
        yield test_client

    test_engine.dispose()
