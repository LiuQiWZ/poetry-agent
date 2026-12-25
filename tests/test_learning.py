"""Stage 2 tests: user-isolated sequential progress, preview rules, and uniqueness constraints."""

import json
from datetime import date
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.delivery import DeliveryRecord
from app.models.processed_event import ProcessedEvent
from app.services.learning_service import LearningService
from app.services.poem_service import PoemService


def _seed_poems(db: Session, count: int = 3) -> None:
    poems = json.loads(Path("data/poems.json").read_text(encoding="utf-8"))[:count]
    PoemService().import_poems(db, poems)


def test_user_sequence_advance_and_preview_isolation(db_session: Session) -> None:
    """Previewing next poem must not advance sequence_no; advancing must isolate by user."""
    _seed_poems(db_session, count=3)
    poem_service = PoemService()
    learning_service = LearningService()

    # User A starts at 1, preview does not mutate sequence_no
    today_a = poem_service.get_today_poem_for_user(db_session, "ou_user_a")
    assert today_a.next_sequence_no == 1
    assert today_a.current_poem is None
    assert today_a.next_poem is not None
    assert today_a.next_poem.sequence_no == 1

    preview_a = poem_service.preview_next_poem_for_user(db_session, "ou_user_a")
    assert preview_a.sequence_no == 1
    assert poem_service.get_today_poem_for_user(db_session, "ou_user_a").next_sequence_no == 1

    # Advance User A to poem 1 -> next_sequence_no becomes 2
    user_a = poem_service.advance_user_to_next_poem(db_session, "ou_user_a")
    assert user_a.next_sequence_no == 2
    assert user_a.current_poem_id is not None

    # User B remains completely isolated at sequence_no=1
    today_b = poem_service.get_today_poem_for_user(db_session, "ou_user_b")
    assert today_b.next_sequence_no == 1
    assert today_b.current_poem is None
    assert today_b.next_poem is not None
    assert today_b.next_poem.sequence_no == 1

    # Switching current dialogue poem for User A preserves next_sequence_no=2
    poem_3 = poem_service.get_poem_by_sequence(db_session, 3)
    switched = learning_service.switch_current_poem(db_session, "ou_user_a", poem_3.id)
    assert switched.current_poem_id == poem_3.id
    assert switched.next_sequence_no == 2


def test_learning_record_updates_and_user_isolation(db_session: Session) -> None:
    """Learning records should persist status/mastery updates isolated per user."""
    _seed_poems(db_session, count=2)
    poem_service = PoemService()
    learning_service = LearningService()

    poem_1 = poem_service.get_poem_by_sequence(db_session, 1)
    rec = learning_service.record_study_progress(
        db_session,
        feishu_open_id="ou_alice",
        poem_id=poem_1.id,
        study_status="COMPLETED",
        memorized=True,
        mastery_level=4,
    )
    assert rec.study_status == "COMPLETED"
    assert rec.memorized is True
    assert rec.mastery_level == 4
    assert rec.completed_at is not None

    assert len(learning_service.list_user_records(db_session, "ou_alice")) == 1
    assert len(learning_service.list_user_records(db_session, "ou_bob")) == 0


def test_today_endpoint_user_isolation(client: TestClient) -> None:
    """GET /api/v1/poems/today should isolate user state by X-User-Open-Id header."""
    poems = json.loads(Path("data/poems.json").read_text(encoding="utf-8"))[:2]
    client.post(
        "/api/v1/poems/import",
        json={"poems": poems},
        headers={"Authorization": "Bearer test-admin-token"},
    )

    resp_a = client.get("/api/v1/poems/today", headers={"X-User-Open-Id": "ou_1"})
    resp_b = client.get("/api/v1/poems/today", headers={"X-User-Open-Id": "ou_2"})
    assert resp_a.status_code == 200
    assert resp_b.status_code == 200
    assert resp_a.json()["feishu_open_id"] == "ou_1"
    assert resp_b.json()["feishu_open_id"] == "ou_2"
    assert resp_a.json()["next_poem"]["sequence_no"] == 1
    assert resp_b.json()["next_poem"]["sequence_no"] == 1


def test_delivery_and_processed_event_unique_constraints(db_session: Session) -> None:
    """Unique constraints on delivery_record and processed_event should enforce idempotency."""
    _seed_poems(db_session, count=1)
    poem_1 = PoemService().get_poem_by_sequence(db_session, 1)
    user = LearningService().get_or_create_user(db_session, "ou_unique_test")

    d1 = DeliveryRecord(
        user_id=user.id,
        poem_id=poem_1.id,
        scheduled_date=date(2026, 12, 26),
        status="SUCCESS",
    )
    db_session.add(d1)
    db_session.commit()

    d2 = DeliveryRecord(
        user_id=user.id,
        poem_id=poem_1.id,
        scheduled_date=date(2026, 12, 26),
        status="PENDING",
    )
    db_session.add(d2)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    e1 = ProcessedEvent(event_id="evt_12345", status="SUCCESS")
    db_session.add(e1)
    db_session.commit()

    e2 = ProcessedEvent(event_id="evt_12345", status="RECEIVED")
    db_session.add(e2)
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()
