"""Stage 1 tests: configuration, logging, database connection, exceptions, and health endpoint."""

import logging

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import ResourceNotFoundError
from app.core.logger import SensitiveDataFilter, setup_logging
from app.database.connection import check_database_health, create_db_engine
from app.database.init_db import init_db
from app.main import create_app


def test_health_check_success(client: TestClient) -> None:
    """GET /api/v1/health should return 200 with service and SQLite WAL metadata."""
    response = client.get("/api/v1/health")
    assert response.status_code == 200

    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "poetry-agent-test"
    assert body["environment"] == "test"
    assert body["timezone"] == "Asia/Singapore"
    assert body["database"]["status"] == "ok"
    assert body["database"]["dialect"] == "sqlite"
    assert body["database"]["journal_mode"].lower() == "wal"
    assert body["database"]["foreign_keys"] is True


def test_health_check_database_failure(
    monkeypatch: pytest.MonkeyPatch, client: TestClient
) -> None:
    """GET /api/v1/health should return 503 when database check fails."""

    def fake_fail(_: Session) -> dict[str, str]:
        raise SQLAlchemyError("simulated connection failure")

    monkeypatch.setattr("app.api.health.check_database_health", fake_fail)

    response = client.get("/api/v1/health")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "error"
    assert body["database"]["status"] == "error"


def test_sqlite_pragmas_and_init_db(temp_db_url: str) -> None:
    """Engine initialization should create SQLite directory and enforce WAL & foreign keys."""
    engine = create_db_engine(temp_db_url)
    init_db(engine)
    with Session(engine) as session:
        details = check_database_health(session)
        assert details["status"] == "ok"
        assert details["journal_mode"].lower() == "wal"
        assert details["foreign_keys"] is True
    engine.dispose()


def test_settings_validation() -> None:
    """Settings should validate timezone and log level values."""
    valid = Settings(_env_file=None, app_timezone="Asia/Singapore", log_level="debug")
    assert valid.app_timezone == "Asia/Singapore"
    assert valid.log_level == "DEBUG"

    with pytest.raises(ValidationError):
        Settings(_env_file=None, app_timezone="Invalid/Timezone")

    with pytest.raises(ValidationError):
        Settings(_env_file=None, log_level="VERBOSE")


def test_settings_parses_comma_separated_review_intervals_from_env(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Settings should parse REVIEW_INTERVALS_DAYS=1,3,7,15 from env and .env without JSON error."""
    env_file = tmp_path / ".env"
    env_file.write_text("REVIEW_INTERVALS_DAYS=1,3,7,15\n", encoding="utf-8")

    monkeypatch.delenv("REVIEW_INTERVALS_DAYS", raising=False)
    from_file = Settings(_env_file=env_file)
    assert from_file.review_intervals_days == (1, 3, 7, 15)

    monkeypatch.setenv("REVIEW_INTERVALS_DAYS", "2, 5, 10")
    from_env = Settings(_env_file=None)
    assert from_env.review_intervals_days == (2, 5, 10)

    monkeypatch.setenv("REVIEW_INTERVALS_DAYS", "[1, 3, 7, 15]")
    from_json_env = Settings(_env_file=None)
    assert from_json_env.review_intervals_days == (1, 3, 7, 15)


def test_logger_redacts_sensitive_values(tmp_path) -> None:
    """SensitiveDataFilter should redact configured secrets and token patterns."""
    log_file = tmp_path / "app.log"
    settings = Settings(
        _env_file=None,
        deepseek_api_key="sk-secret-value-12345678",
        feishu_app_secret="feishu_secret_xyz",
        admin_api_token="admin_token_abc",
        log_file=str(log_file),
    )
    logger = setup_logging(settings)
    logger.info(
        "Calling API with key=%s secret=%s header=Bearer mytoken123",
        "sk-secret-value-12345678",
        "feishu_secret_xyz",
    )
    for handler in logging.getLogger().handlers:
        handler.flush()

    content = log_file.read_text(encoding="utf-8")
    assert "sk-secret-value-12345678" not in content
    assert "feishu_secret_xyz" not in content
    assert "mytoken123" not in content
    assert "***REDACTED***" in content

    flt = SensitiveDataFilter(("only_secret",))
    record = logging.LogRecord(
        name="test",
        level=logging.INFO,
        pathname=__file__,
        lineno=1,
        msg="token=%s",
        args=("only_secret",),
        exc_info=None,
    )
    flt.filter(record)
    assert record.args == ("***REDACTED***",)


def test_unified_exception_handlers(test_settings: Settings) -> None:
    """Unified exception handlers should format 404, AppException, and 500 consistently."""
    app = create_app(test_settings)

    @app.get("/api/v1/_test/app-error")
    def trigger_app_error() -> None:
        raise ResourceNotFoundError("Poem not found", detail={"poem_id": 999})

    @app.get("/api/v1/_test/unhandled")
    def trigger_unhandled_error() -> None:
        raise RuntimeError("unexpected boom")

    with TestClient(app, raise_server_exceptions=False) as test_client:
        not_found_resp = test_client.get("/api/v1/does-not-exist")
        assert not_found_resp.status_code == 404
        assert not_found_resp.json()["success"] is False
        assert not_found_resp.json()["error"]["code"] == "HTTP_404"

        app_err_resp = test_client.get("/api/v1/_test/app-error")
        assert app_err_resp.status_code == 404
        assert app_err_resp.json() == {
            "success": False,
            "error": {
                "code": "RESOURCE_NOT_FOUND",
                "message": "Poem not found",
                "detail": {"poem_id": 999},
            },
        }

        unhandled_resp = test_client.get("/api/v1/_test/unhandled")
        assert unhandled_resp.status_code == 500
        assert unhandled_resp.json() == {
            "success": False,
            "error": {
                "code": "INTERNAL_SERVER_ERROR",
                "message": "Internal server error",
            },
        }
