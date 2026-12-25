"""Protected administrative endpoints for push testing, triggering, and monitoring."""

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.orm import Session

from app.api.deps import require_admin_token
from app.database.connection import get_db
from app.schemas.admin import (
    AdminPushStatusResponse,
    AdminPushTestRequest,
    AdminPushTestResponse,
    AdminPushTriggerRequest,
    AdminPushTriggerResponse,
    DeliveryOutcomeItem,
    DeliveryRecordItem,
)
from app.services.delivery_service import DeliveryService

router = APIRouter(
    prefix="/admin",
    tags=["admin"],
    dependencies=[Depends(require_admin_token)],
)


def get_delivery_service() -> DeliveryService:
    """Provide DeliveryService instance (overridable in tests)."""
    return DeliveryService()


@router.post("/push/test", response_model=AdminPushTestResponse, summary="Send a test Rich push")
def push_test(
    payload: AdminPushTestRequest,
    db: Session = Depends(get_db),
    delivery_service: DeliveryService = Depends(get_delivery_service),
) -> AdminPushTestResponse:
    """Send a one-off Rich poem message without mutating delivery_record or progress."""
    result, seq_no = delivery_service.send_test_push(
        db,
        feishu_open_id=payload.feishu_open_id.strip(),
        sequence_no=payload.sequence_no,
    )
    return AdminPushTestResponse(
        success=result.success,
        feishu_open_id=payload.feishu_open_id.strip(),
        sequence_no=seq_no,
        message_id=result.message_id,
        error_message=result.error_message,
    )


@router.post("/push/trigger", response_model=AdminPushTriggerResponse, summary="Trigger daily push scan")
def push_trigger(
    payload: AdminPushTriggerRequest,
    db: Session = Depends(get_db),
    delivery_service: DeliveryService = Depends(get_delivery_service),
) -> AdminPushTriggerResponse:
    """Manually run the idempotent daily push scan (supports optional user & force)."""
    summary = delivery_service.run_scheduled_scan(
        db,
        target_open_id=payload.feishu_open_id.strip() if payload.feishu_open_id else None,
        force=payload.force,
    )
    return AdminPushTriggerResponse(
        checked_users=summary.checked_users,
        sent=summary.sent,
        skipped=summary.skipped,
        failed=summary.failed,
        uncertain=summary.uncertain,
        outcomes=[
            DeliveryOutcomeItem(
                feishu_open_id=o.feishu_open_id,
                status=o.status,
                reason=o.reason,
                poem_id=o.poem_id,
                sequence_no=o.sequence_no,
                delivery_id=o.delivery_id,
            )
            for o in summary.outcomes
        ],
    )


@router.get("/push/status", response_model=AdminPushStatusResponse, summary="Inspect scheduler & delivery status")
def push_status(
    request: Request,
    status: str | None = Query(default=None),
    feishu_open_id: str | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    delivery_service: DeliveryService = Depends(get_delivery_service),
) -> AdminPushStatusResponse:
    """Return scheduler job state and recent delivery_record entries."""
    scheduler = getattr(request.app.state, "scheduler", None)
    scheduler_info = (
        scheduler.get_status()
        if scheduler is not None
        else {"running": False, "lock_acquired": False, "jobs": []}
    )
    records = delivery_service.list_recent_deliveries(
        db,
        limit=limit,
        status=status,
        feishu_open_id=feishu_open_id,
    )
    return AdminPushStatusResponse(
        scheduler=scheduler_info,
        recent_deliveries=[DeliveryRecordItem.model_validate(r) for r in records],
    )
