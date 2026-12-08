"""Background automation: a periodic job that heals orders and watches stock.

It runs on a timer inside the API process (see `app/factory.py`) and can also be
triggered on demand with `POST /automation/run`.

Each cycle:
  1. retries orders stuck in PENDING / PROCESSING (e.g. the payment API was down),
  2. retries PAID orders that still have no shipment,
  3. flags orders that exhausted their retries as "needs attention",
  4. warns about products running low on stock.
"""

import logging
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.orm.exc import StaleDataError

from app.config import Settings
from app.integrations.client import ExternalApiClient
from app.models import Order, OrderStatus, Product, utcnow
from app.schemas import AutomationReport
from app.services import order_workflow as workflow

logger = logging.getLogger(__name__)


def run_automation_cycle(
    session_factory: sessionmaker[Session],
    gateway: ExternalApiClient,
    settings: Settings,
    *,
    min_age_seconds: float | None = None,
) -> AutomationReport:
    """`min_age_seconds`: only touch orders not updated for this long (default: STALE_ORDER_MINUTES)."""
    min_age = settings.stale_order_minutes * 60 if min_age_seconds is None else min_age_seconds
    cutoff = utcnow() - timedelta(seconds=min_age)
    report = AutomationReport()

    with session_factory() as db:
        stuck_ids = list(
            db.scalars(
                select(Order.id).where(Order.status.in_([OrderStatus.PENDING, OrderStatus.PROCESSING]), Order.updated_at <= cutoff)
            )
        )
        for order_id in stuck_ids:
            try:
                workflow.process_order(db, gateway, settings, order_id)
                report.retried_processing += 1
            except StaleDataError:  # someone else is handling this order right now
                db.rollback()
                logger.info("order_concurrent_update_skipped", extra={"order_id": order_id})
            except Exception:  # one bad order must never stop the whole run
                db.rollback()
                report.errors += 1
                logger.exception("automation_order_failed", extra={"order_id": order_id, "step": "processing"})

        unshipped = list(
            db.scalars(
                select(Order).where(Order.status == OrderStatus.PAID, Order.tracking_number.is_(None), Order.updated_at <= cutoff)
            )
        )
        for order in unshipped:
            if order.shipping_attempts >= settings.max_order_attempts:
                report.needs_attention.append(order.id)
                logger.error("order_needs_attention", extra={"order_id": order.id, "shipping_attempts": order.shipping_attempts})
                continue
            try:
                workflow.ship_order(db, gateway, order)
                report.retried_shipping += 1
            except StaleDataError:
                db.rollback()
                logger.info("order_concurrent_update_skipped", extra={"order_id": order.id})
            except Exception:
                db.rollback()
                report.errors += 1
                logger.exception("automation_order_failed", extra={"order_id": order.id, "step": "shipping"})

        report.low_stock_skus = list(
            db.scalars(select(Product.sku).where(Product.stock <= settings.low_stock_threshold).order_by(Product.sku))
        )
        if report.low_stock_skus:
            logger.warning("low_stock", extra={"skus": report.low_stock_skus, "threshold": settings.low_stock_threshold})

    logger.info("automation_cycle_finished", extra=report.model_dump())
    return report
