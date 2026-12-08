"""Entry points run by FastAPI BackgroundTasks / the scheduler (they own their DB session)."""

import logging

from sqlalchemy.orm.exc import StaleDataError

from app.dependencies import Container
from app.services import order_workflow as workflow

logger = logging.getLogger(__name__)


def run_order_processing(container: Container, order_id: int) -> None:
    """Process one order in the background. Never raises: failures are logged, and the
    automation job will pick the order up again later."""
    with container.session_factory() as db:
        try:
            workflow.process_order(db, container.gateway, container.settings, order_id)
        except StaleDataError:
            db.rollback()  # another worker updated the order first; it owns the outcome
            logger.info("order_concurrent_update_skipped", extra={"order_id": order_id})
        except Exception:
            db.rollback()
            logger.exception("order_processing_crashed", extra={"order_id": order_id})
