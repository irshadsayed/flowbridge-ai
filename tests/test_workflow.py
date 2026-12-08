"""The interesting part: what happens when partner APIs misbehave."""

import pytest
from sqlalchemy.orm.exc import StaleDataError

from app.exceptions import InvalidTransitionError
from app.models import Order, OrderStatus
from app.services import order_workflow as workflow
from app.services.automation import run_automation_cycle
from tests.conftest import get_stock, order_payload


def _status(client, order):
    return client.get(f"/orders/{order['id']}").json()


def test_declined_payment_fails_order_and_returns_stock(client, products, partner):
    order = client.post("/orders", json=order_payload(email="bob@decline.test")).json()
    final = _status(client, order)
    assert final["status"] == "failed"
    assert final["failure_reason"] == "payment_declined"
    assert get_stock(client, "KEYB-001") == 50  # reservation was released
    assert partner.calls["charge"] == 1  # declines are permanent: no pointless retries
    assert partner.calls["shipment"] == 0


def test_transient_payment_errors_are_retried_by_the_client(client, products, partner):
    order = client.post("/orders", json=order_payload(email="carol@flaky.test")).json()
    assert _status(client, order)["status"] == "shipped"
    assert partner.calls["charge"] == 3  # 2 failures + 1 success within a single processing run
    assert len(partner.charges) == 1     # ... and exactly one real charge


def test_payment_outage_leaves_order_processing_and_automation_recovers_it(client, products, partner, container):
    order = client.post("/orders", json=order_payload(email="dave@outage.test")).json()
    current = _status(client, order)
    assert current["status"] == "processing"
    assert current["failure_reason"] == "payment_service_unavailable"
    assert "payment.retry_scheduled" in [e["event_type"] for e in current["events"]]

    report = run_automation_cycle(container.session_factory, container.gateway, container.settings, min_age_seconds=0)
    assert report.retried_processing == 1
    recovered = _status(client, order)
    # payment recovered on the retry; the carrier (also "outage") is still down for this first cycle
    assert recovered["status"] == "paid"
    assert recovered["failure_reason"] == "shipping_unavailable"
    run_automation_cycle(container.session_factory, container.gateway, container.settings, min_age_seconds=0)
    assert _status(client, order)["status"] == "shipped"
    assert len(partner.charges) == 1  # idempotent: never charged twice


def test_shipping_outage_leaves_order_paid_and_automation_ships_it(client, products, partner, container):
    partner.fail_next("shipment", times=3)
    order = client.post("/orders", json=order_payload()).json()
    stuck = _status(client, order)
    assert stuck["status"] == "paid"
    assert stuck["failure_reason"] == "shipping_unavailable"
    assert stuck["tracking_number"] is None

    report = run_automation_cycle(container.session_factory, container.gateway, container.settings, min_age_seconds=0)
    assert report.retried_shipping == 1
    shipped = _status(client, order)
    assert shipped["status"] == "shipped" and shipped["tracking_number"]
    assert shipped["failure_reason"] is None


def test_automation_ignores_recent_orders_by_default(client, products, partner, container):
    client.post("/orders", json=order_payload(email="dave@outage.test"))
    report = run_automation_cycle(container.session_factory, container.gateway, container.settings)  # default: 15 minutes
    assert report.retried_processing == 0


def test_order_is_failed_after_max_attempts(client, products, partner, container):
    partner.fail_next("charge", times=100)  # permanent outage
    order = client.post("/orders", json=order_payload()).json()
    assert _status(client, order)["status"] == "processing"  # attempt 1
    run_automation_cycle(container.session_factory, container.gateway, container.settings, min_age_seconds=0)  # attempt 2
    assert _status(client, order)["status"] == "processing"
    run_automation_cycle(container.session_factory, container.gateway, container.settings, min_age_seconds=0)  # attempt 3
    final = _status(client, order)
    assert final["status"] == "failed"
    assert final["failure_reason"] == "payment_service_unavailable"
    assert get_stock(client, "KEYB-001") == 50  # stock released


def test_orders_that_cannot_be_shipped_are_flagged_for_attention(client, products, partner, container):
    partner.fail_next("shipment", times=100)
    order = client.post("/orders", json=order_payload()).json()
    report = None
    for _ in range(3):
        report = run_automation_cycle(container.session_factory, container.gateway, container.settings, min_age_seconds=0)
    assert order["id"] in report.needs_attention
    assert _status(client, order)["status"] == "paid"


def test_stock_running_out_between_acceptance_and_processing_fails_the_order(client, products, container):
    # Accepted (stock was fine) ...
    from app.crud import create_order
    from app.schemas import OrderCreate

    with container.session_factory() as db:
        order = create_order(db, OrderCreate(**order_payload(items=[{"sku": "KEYB-001", "quantity": 50}])))
        order_id = order.id
    # ... but someone else takes the stock before the background job runs.
    client.patch(f"/products/{products['KEYB-001']['id']}", json={"stock": 10})

    with container.session_factory() as db:
        workflow.process_order(db, container.gateway, container.settings, order_id)
        final = db.get(Order, order_id)
        assert final.status == OrderStatus.FAILED
        assert final.failure_reason == "insufficient_stock"
    assert get_stock(client, "KEYB-001") == 10  # nothing was partially reserved


def test_illegal_transitions_are_blocked(client, products, container):
    client.post("/orders", json=order_payload())
    with container.session_factory() as db:
        order = db.query(Order).one()
        with pytest.raises(InvalidTransitionError):
            workflow.transition(db, order, OrderStatus.PENDING)  # shipped -> pending makes no sense
        with pytest.raises(InvalidTransitionError):
            workflow.transition(db, order, OrderStatus.PAID)


def test_processing_a_finished_order_again_is_a_no_op(client, products, partner, container):
    order = client.post("/orders", json=order_payload()).json()
    with container.session_factory() as db:
        workflow.process_order(db, container.gateway, container.settings, order["id"])
    assert partner.calls["charge"] == 1
    assert get_stock(client, "KEYB-001") == 48  # not reserved twice


def test_concurrent_workers_cannot_both_process_the_same_order(client, products, partner, container):
    """Optimistic locking: a worker holding a stale copy of the order is stopped, not allowed to double-apply."""
    from app.crud import create_order
    from app.schemas import OrderCreate

    with container.session_factory() as db:
        order_id = create_order(db, OrderCreate(**order_payload())).id

    slow_worker = container.session_factory()
    stale_copy = slow_worker.get(Order, order_id)  # loaded early: still sees status=PENDING (keep the reference!)
    assert stale_copy.status == OrderStatus.PENDING

    with container.session_factory() as fast_worker:  # meanwhile another worker finishes the order
        workflow.process_order(fast_worker, container.gateway, container.settings, order_id)

    with pytest.raises(StaleDataError):
        workflow.process_order(slow_worker, container.gateway, container.settings, order_id)
    slow_worker.rollback()
    slow_worker.close()

    assert partner.calls["charge"] == 1
    assert get_stock(client, "KEYB-001") == 48  # reserved once, not twice
    events = [e["event_type"] for e in client.get("/orders/1").json()["events"]]
    assert events.count("order.paid") == 1
