import json
import logging

from fastapi import APIRouter, Depends, Request, Response
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import schemas
from app.dependencies import Container, get_container, get_db
from app.errors import format_validation_errors
from app.exceptions import UnprocessableError, WebhookAuthError
from app.models import WebhookEvent
from app.services.webhooks import handle_webhook
from app.webhook_security import verify_signature

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post(
    "/carrier",
    response_model=schemas.WebhookResult,
    summary="Receive carrier / shop events (HMAC signed)",
    responses={401: {"model": schemas.ErrorResponse}, 422: {"model": schemas.ErrorResponse}},
)
async def carrier_webhook(
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    container: Container = Depends(get_container),
):
    """Send header `X-Signature: sha256=<HMAC-SHA256 of the raw body using WEBHOOK_SECRET>`.

    Events: `shipment.in_transit`, `shipment.delivered`, `order.cancelled`.
    """
    raw = await request.body()  # signature must be checked on the exact bytes received

    if not verify_signature(container.settings.webhook_secret, raw, request.headers.get("X-Signature")):
        logger.warning("webhook_rejected", extra={"reason": "bad_signature"})
        raise WebhookAuthError("Missing or invalid X-Signature header")

    try:
        event = schemas.WebhookPayload.model_validate_json(raw)
    except ValidationError as exc:
        raise UnprocessableError(
            "Invalid webhook payload", code="invalid_webhook_payload", details=format_validation_errors(json.loads(exc.json()))
        ) from None

    result = _run(db, container, event, raw.decode())
    if result.status == "ignored":
        response.status_code = 202
    return result


def _run(db: Session, container: Container, event: schemas.WebhookPayload, raw: str) -> schemas.WebhookResult:
    # Sync DB work inside an async endpoint is fine here (short, local SQLite); for a
    # heavier workload you would push the event onto a queue and return immediately.
    return handle_webhook(db, container.gateway, event, raw)


@router.get("/events", response_model=list[schemas.WebhookEventOut], summary="Recently received webhook events")
def list_events(limit: int = 50, db: Session = Depends(get_db)):
    return list(db.scalars(select(WebhookEvent).order_by(WebhookEvent.id.desc()).limit(min(max(limit, 1), 200))))
