"""Incoming webhook processing (carrier -> FlowBridge).

Behaviour worth knowing:
  * Idempotent: the same `event_id` is never applied twice (senders retry!).
  * An event for an unknown order, or one that would be an illegal status change,
    is recorded and answered with `ignored` (HTTP 202) instead of an error -
    retrying it would never help, and failing would just make the sender retry forever.
  * If handling fails for a *temporary* reason (e.g. refund API down) the event stays
    unprocessed and we return an error, so the sender's retry gets another chance.
"""

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import crud
from app.exceptions import InvalidTransitionError
from app.integrations.client import ExternalApiClient
from app.models import Order, OrderStatus, WebhookEvent, utcnow
from app.schemas import WebhookPayload, WebhookResult
from app.services import order_workflow as workflow

logger = logging.getLogger(__name__)


def handle_webhook(db: Session, gateway: ExternalApiClient, event: WebhookPayload, raw_body: str) -> WebhookResult:
    stored = db.scalar(select(WebhookEvent).where(WebhookEvent.event_id == event.event_id))
    if stored and stored.processed:
        logger.info("webhook_duplicate", extra={"event_id": event.event_id})
        return WebhookResult(status="duplicate", event_id=event.event_id)

    if stored is None:
        stored = WebhookEvent(event_id=event.event_id, event_type=event.event_type, payload=raw_body)
        db.add(stored)
        db.commit()

    order = _find_order(db, event)
    if order is None:
        return _finish(db, stored, "ignored", reason="order_not_found")

    try:
        _apply(db, gateway, order, event)
    except InvalidTransitionError as exc:
        db.rollback()
        return _finish(db, stored, "ignored", reason="invalid_transition", error=exc.message, order=order)

    logger.info("webhook_processed", extra={"event_id": event.event_id, "event_type": event.event_type, "order_id": order.id})
    return _finish(db, stored, "processed", order=order)


def _find_order(db: Session, event: WebhookPayload) -> Order | None:
    if event.data.order_ref:
        order = crud.get_order_by_external_id(db, event.data.order_ref)
        if order:
            return order
    if event.data.tracking_number:
        return crud.get_order_by_tracking_number(db, event.data.tracking_number)
    return None


def _apply(db: Session, gateway: ExternalApiClient, order: Order, event: WebhookPayload) -> None:
    if event.event_type == "shipment.delivered":
        workflow.transition(db, order, OrderStatus.DELIVERED, "Carrier confirmed delivery")
        db.commit()
    elif event.event_type == "shipment.in_transit":
        if order.status != OrderStatus.SHIPPED:
            raise InvalidTransitionError(f"Order is {order.status.value}, not shipped")
        workflow.record_event(db, order, "shipment.in_transit", "Carrier reports parcel in transit")
        db.commit()
    elif event.event_type == "order.cancelled":
        workflow.cancel_order(db, gateway, order, event.data.reason or "Cancelled via webhook")


def _finish(db: Session, stored: WebhookEvent, status: str, *, reason: str | None = None, error: str | None = None, order: Order | None = None) -> WebhookResult:
    stored.processed = True
    stored.outcome = status if reason is None else f"{status}:{reason}"
    stored.error = error
    stored.processed_at = utcnow()
    db.commit()
    return WebhookResult(
        status=status,  # type: ignore[arg-type]
        event_id=stored.event_id,
        reason=reason,
        order_status=order.status if order else None,
    )
