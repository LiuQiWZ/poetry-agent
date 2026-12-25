"""Stage 2 tests: 7-table schema initialization, JSON import, and poem endpoints."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from app.core.exceptions import AppException
from app.services.poem_service import PoemService
from scripts import import_poems as import_script


def _load_sample_poems() -> list[dict]:
    data_path = Path("data/poems.json")
    return json.loads(data_path.read_text(encoding="utf-8"))


def test_seven_tables_created(db_session: Session) -> None:
    """Database initialization should create all seven Stage 2 tables."""
    inspector = inspect(db_session.bind)
    tables = set(inspector.get_table_names())
    expected = {
        "poem",
        "user",
        "learning_record",
        "conversation",
        "delivery_record",
        "review_record",
        "processed_event",
    }
    assert expected.issubset(tables)


def test_import_real_ten_poems_and_skip_duplicates(db_session: Session) -> None:
    """Importing data/poems.json should insert 10 poems and skip duplicates on rerun."""
    poems = _load_sample_poems()
    assert len(poems) >= 10

    service = PoemService()
    first = service.import_poems(db_session, poems)
    assert first.total == len(poems)
    assert first.inserted == len(poems)
    assert first.updated == 0
    assert first.skipped == 0

    second = service.import_poems(db_session, poems)
    assert second.total == len(poems)
    assert second.inserted == 0
    assert second.updated == 0
    assert second.skipped == len(poems)

    # Verify original lines preserved verbatim with line breaks
    first_poem = service.get_poem_by_sequence(db_session, 1)
    assert first_poem.title == "静夜思"
    assert first_poem.lines == [
        "床前明月光，",
        "疑是地上霜。",
        "举头望明月，",
        "低头思故乡。",
    ]


def test_import_update_mode_updates_explanatory_fields(db_session: Session) -> None:
    """Explicit update_existing=True should update explanatory fields without changing ID."""
    poems = _load_sample_poems()[:2]
    service = PoemService()
    service.import_poems(db_session, poems)
    original = service.get_poem_by_sequence(db_session, 1)

    modified = json.loads(json.dumps(poems))
    modified[0]["appreciation"] = "更新后的文学赏析说明"
    res = service.import_poems(db_session, modified, update_existing=True)
    assert res.inserted == 0
    assert res.updated == 2
    assert res.skipped == 0

    updated = service.get_poem_by_sequence(db_session, 1)
    assert updated.id == original.id
    assert updated.appreciation == "更新后的文学赏析说明"


def test_import_missing_required_field_rolls_back(db_session: Session) -> None:
    """Missing required fields should reject the whole batch cleanly via transaction rollback."""
    poems = _load_sample_poems()[:2]
    bad_poems = json.loads(json.dumps(poems))
    del bad_poems[1]["category"]

    service = PoemService()
    with pytest.raises(AppException) as exc_info:
        service.import_poems(db_session, bad_poems)
    assert exc_info.value.error_code == "INVALID_IMPORT_DATA"

    listing = service.list_poems(db_session)
    assert listing.total == 0


def test_import_duplicate_sequence_within_batch_fails(db_session: Session) -> None:
    """Duplicate sequence_no inside the same payload should fail validation cleanly."""
    poems = _load_sample_poems()[:2]
    dup_poems = json.loads(json.dumps(poems))
    dup_poems[1]["sequence_no"] = dup_poems[0]["sequence_no"]

    service = PoemService()
    with pytest.raises(AppException) as exc_info:
        service.import_poems(db_session, dup_poems)
    assert exc_info.value.error_code == "DUPLICATE_SEQUENCE_NO"


def test_poem_http_endpoints_and_admin_auth(client: TestClient) -> None:
    """Poem query and admin import endpoints should validate auth, ordering, and 404 errors."""
    poems = _load_sample_poems()

    unauth = client.post("/api/v1/poems/import", json={"poems": poems})
    assert unauth.status_code == 401

    bad_auth = client.post(
        "/api/v1/poems/import",
        json={"poems": poems},
        headers={"Authorization": "Bearer wrong-token"},
    )
    assert bad_auth.status_code == 401

    ok_resp = client.post(
        "/api/v1/poems/import",
        json={"poems": poems},
        headers={"Authorization": "Bearer test-admin-token"},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["inserted"] == len(poems)

    list_resp = client.get("/api/v1/poems?skip=0&limit=5")
    assert list_resp.status_code == 200
    list_body = list_resp.json()
    assert list_body["total"] == len(poems)
    assert [item["sequence_no"] for item in list_body["items"]] == [1, 2, 3, 4, 5]

    seq_resp = client.get("/api/v1/poems/sequence/10")
    assert seq_resp.status_code == 200
    assert seq_resp.json()["title"] == "春望"
    assert len(seq_resp.json()["lines"]) == 8

    detail_resp = client.get(f"/api/v1/poems/{seq_resp.json()['id']}")
    assert detail_resp.status_code == 200
    assert detail_resp.json()["sequence_no"] == 10

    missing_seq = client.get("/api/v1/poems/sequence/999")
    assert missing_seq.status_code == 404
    assert missing_seq.json()["error"]["code"] == "RESOURCE_NOT_FOUND"

    missing_id = client.get("/api/v1/poems/99999")
    assert missing_id.status_code == 404
    assert missing_id.json()["error"]["code"] == "RESOURCE_NOT_FOUND"


def test_import_cli_script_with_temp_db(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """scripts/import_poems.py should import, skip duplicates, and support --update."""
    from sqlalchemy.orm import sessionmaker
    from app.database.connection import create_db_engine
    from app.database.init_db import init_db

    db_url = f"sqlite:///{tmp_path / 'cli_test.db'}"
    test_engine = create_db_engine(db_url)
    TestingSession = sessionmaker(
        bind=test_engine, autocommit=False, autoflush=False, expire_on_commit=False
    )

    monkeypatch.setattr(import_script, "setup_logging", lambda: None)
    monkeypatch.setattr(import_script, "init_db", lambda: init_db(test_engine))
    monkeypatch.setattr(import_script, "SessionLocal", TestingSession)

    total = len(_load_sample_poems())

    rc1 = import_script.main(["--file", "data/poems.json"])
    assert rc1 == 0
    out1 = capsys.readouterr().out
    assert f"inserted={total}" in out1

    rc2 = import_script.main(["--file", "data/poems.json"])
    assert rc2 == 0
    out2 = capsys.readouterr().out
    assert f"skipped={total}" in out2

    rc3 = import_script.main(["--file", "data/poems.json", "--update"])
    assert rc3 == 0
    out3 = capsys.readouterr().out
    assert f"updated={total}" in out3

    test_engine.dispose()
