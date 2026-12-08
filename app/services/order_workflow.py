"""The order-processing state machine.

    PENDING -> PROCESSING -> PAID -> SHIPPED -> DELIVERED
                  |            \
                  v             -> CANCELLED (refund)
               FAILED

Rules that keep it safe to re-run (important for retries and automation):
  * every status change goes through `transition()`, which enforces ALLOWED_TRANSITIONS
    and writes an audit event;
  * stock is reserved once (`stock_reserved` flag) and released exactly once;
  * partner calls use stable idempotency keys, so repeating a step cannot double-charge
    or create a second shipment.
"""

import logging

from sqlalchemy import update
from sqlalchemy.orm import Session

from app.config import Settings
from app.exceptions import (
    ExternalRejectedError,
    ExternalServiceError,
    InvalidTransitionError,
    PaymentDeclinedError,
)
from app.integrations.client import ExternalApiClient
from app.models import ALLOWED_TRANSITIONS, Order, OrderEvent, OrderStatus, Product

logger = logging.getLogger(__name__)


# ------------------------------------------------------------------ helpers
def record_event(
    db: Session, order: Order, event_type: str, message: str = "", *, from_status: str | None = None, to_status: str | None = None
) -> None:
    db.add(OrderEvent(order_id=order.id, event_type=event_type, message=message[:500], from_status=from_status, to_status=to_status))


def transition(db: Session, order: Order, new_status: OrderStatus, message: str = "") -> None:
    if new_status not in ALLOWED_TRANSITIONS[order.status]:
        raise InvalidTransitionError(
            f"Cannot move order from {order.status.value} to {new_status.value}",
            details={"from": order.status.value, "to": new_status.value},
        )
    old = order.status
    order.status = new_status
    record_event(db, order, f"order.{new_status.value}", message, from_status=old.value, to_status=new_status.value)
    logger.info(
        "order_status_changed",
        extra={"order_id": order.id, "order_ref": order.external_id, "from_status": old.value, "to_status": new_status.value},
    )


def reserve_stock(db: Session, order: Order) -> bool:
    """Atomically take stock. `UPDATE ... WHERE stock >= qty` cannot oversell, even under concurrency."""
    for item in order.items:
        result = db.execute(
            update(Product).where(Product.sku == item.sku, Product.stock >= item.quantity).values(stock=Product.stock - item.quantity)
        )
        if result.rowcount != 1:
            db.rollback()  # undo any items already reserved in this call
            return False
    order.stock_reserved = True
    return True


def release_stock(db: Session, order: Order) -> None:
    if not order.stock_reserved:
        return
    for item in order.items:
        db.execute(update(Product).where(Product.sku == item.sku).values(stock=Product.stock + item.quantity))
    order.stock_reserved = False


def fail_order(db: Session, order: Order, reason: str, message: str) -> None:
    release_stock(db, order)
    order.failure_reason = reason
    transition(db, order, OrderStatus.FAILED, message)
    db.commit()
    logger.warning("order_failed", extra={"order_id": order.id, "order_ref": order.external_id, "reason": reason})


# ------------------------------------------------------------------- steps
def process_order(db: Session, gateway: ExternalApiClient, settings: Settings, order_id: int) -> Order | None:
    """Reserve stock, take payment, then try to ship. Safe to call again for PENDING/PROCESSING orders."""
    order = db.get(Order, order_id)
    if order is None:
        logger.error("order_missing", extra={"order_id": order_id})
        return None
    if order.status not in (OrderStatus.PENDING, OrderStatus.PROCESSING):
        logger.info("order_processing_skipped", extra={"order_id": order.id, "status": order.status.value})
        return order

    order.attempts += 1
    if order.status == OrderStatus.PENDING:
        transition(db, order, OrderStatus.PROCESSING, "Processing started")

    db.commit()  # persist PROCESSING before touching stock

    if not order.stock_reserved and not reserve_stock(db, order):
        fail_order(db, order, "insufficient_stock", "Stock ran out before the order could be reserved")
        return order
    db.commit()

    try:
        payment = gateway.charge_payment(
            order_ref=order.external_id,
            amount_cents=order.total_cents,
            currency=order.currency,
            customer_email=order.customer_email,
        )
    except PaymentDeclinedError:
        fail_order(db, order, "payment_declined", "Payment gateway declined the charge")
        return order
    except ExternalRejectedError as exc:
        fail_order(db, order, "payment_rejected", f"Payment gateway rejected the request: {exc.message}")
        return order
    except ExternalServiceError as exc:
        if order.attempts >= settings.max_order_attempts:
            fail_order(db, order, "payment_service_unavailable", f"Giving up after {order.attempts} attempts: {exc.message}")
        else:
            order.failure_reason = "payment_service_unavailable"
            record_event(db, order, "payment.retry_scheduled", f"Attempt {order.attempts} failed; will retry: {exc.message}")
            db.commit()
            logger.warning("payment_retry_scheduled", extra={"order_id": order.id, "attempts": order.attempts})
        return order

    order.payment_reference = payment.reference
    order.failure_reason = None
    transition(db, order, OrderStatus.PAID, f"Payment captured ({payment.reference})")
    db.commit()

    ship_order(db, gateway, order)
    return order


def ship_order(db: Session, gateway: ExternalApiClient, order: Order) -> Order:
    """Create the shipment for a PAID order. On failure the order simply stays PAID for a later retry."""
    if order.status != OrderStatus.PAID or order.tracking_number:
        return order

    order.shipping_attempts += 1
    try:
        shipment = gateway.create_shipment(
            order_ref=order.external_id,
            customer_email=order.customer_email,
            items=[{"sku": i.sku, "quantity": i.quantity} for i in order.items],
        )
    except (ExternalServiceError, ExternalRejectedError) as exc:
        order.failure_reason = "shipping_unavailable"
        record_event(db, order, "shipment.retry_scheduled", f"Shipping attempt {order.shipping_attempts} failed: {exc.message}")
        db.commit()
        logger.warning("shipment_failed", extra={"order_id": order.id, "attempts": order.shipping_attempts})
        return order

    order.tracking_number = shipment.tracking_number
    order.failure_reason = None
    transition(db, order, OrderStatus.SHIPPED, f"Shipped with {shipment.carrier}: {shipment.tracking_number}")
    db.commit()
    return order


def cancel_order(db: Session, gateway: ExternalApiClient, order: Order, reason: str) -> Order:
    """Cancel a PENDING or PAID order. A PAID order is refunded first; if the refund fails the order is left untouched."""
    if order.status not in (OrderStatus.PENDING, OrderStatus.PAID):
        raise InvalidTransitionError(
            f"Cannot cancel an order that is {order.status.value}",
            details={"from": order.status.value, "to": OrderStatus.CANCELLED.value},
        )
    if order.status == OrderStatus.PAID and order.payment_reference:
        gateway.refund_payment(payment_reference=order.payment_reference)  # may raise ExternalServiceError
    release_stock(db, order)
    transition(db, order, OrderStatus.CANCELLED, reason)
    db.commit()
    return order
