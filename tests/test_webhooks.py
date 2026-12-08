from tests.conftest import get_stock, order_payload, signed_post


def _shipped_order(client):
    return client.post("/orders", json=order_payload()).json()["id"], None


def _event(event_id, event_type, **data):
    return {"event_id": event_id, "event_type": event_type, "data": data}


def test_rejects_missing_or_wrong_signature(client, products):
    body = _event("evt-1", "shipment.delivered", order_ref="SHOP-1001")
    assert client.post("/webhooks/carrier", json=body).status_code == 401  # no header
    wrong = signed_post(client, body, secret="not-the-secret")
    assert wrong.status_code == 401
    assert wrong.json()["error"]["code"] == "invalid_webhook_signature"
    assert client.get("/webhooks/events").json() == []  # nothing was stored


def test_signature_covers_the_exact_body(client, products):
    import json

    from app.webhook_security import sign_payload

    original = json.dumps(_event("evt-1", "shipment.delivered", order_ref="SHOP-1001")).encode()
    tampered = json.dumps(_event("evt-1", "shipment.delivered", order_ref="SHOP-9999")).encode()
    response = client.post(
        "/webhooks/carrier", content=tampered, headers={"X-Signature": sign_payload("test-secret", original)}
    )
    assert response.status_code == 401


def test_delivered_event_updates_order(client, products):
    order_id, _ = _shipped_order(client)
    response = signed_post(client, _event("evt-1", "shipment.delivered", order_ref="SHOP-1001"))
    assert response.status_code == 200
    assert response.json() == {"status": "processed", "event_id": "evt-1", "reason": None, "order_status": "delivered"}

    order = client.get(f"/orders/{order_id}").json()
    assert order["status"] == "delivered"
    assert order["events"][-1]["event_type"] == "order.delivered"


def test_order_can_be_found_by_tracking_number(client, products):
    order_id, _ = _shipped_order(client)
    tracking = client.get(f"/orders/{order_id}").json()["tracking_number"]
    response = signed_post(client, _event("evt-2", "shipment.delivered", tracking_number=tracking))
    assert response.json()["order_status"] == "delivered"


def test_duplicate_events_are_applied_once(client, products):
    order_id, _ = _shipped_order(client)
    body = _event("evt-1", "shipment.delivered", order_ref="SHOP-1001")
    assert signed_post(client, body).json()["status"] == "processed"
    again = signed_post(client, body)
    assert again.status_code == 200 and again.json()["status"] == "duplicate"

    events = client.get(f"/orders/{order_id}").json()["events"]
    assert [e["event_type"] for e in events].count("order.delivered") == 1
    assert len(client.get("/webhooks/events").json()) == 1


def test_unknown_order_is_acknowledged_but_ignored(client, products):
    response = signed_post(client, _event("evt-3", "shipment.delivered", order_ref="SHOP-DOES-NOT-EXIST"))
    assert response.status_code == 202
    assert response.json()["status"] == "ignored" and response.json()["reason"] == "order_not_found"
    stored = client.get("/webhooks/events").json()[0]
    assert stored["event_id"] == "evt-3" and stored["outcome"] == "ignored:order_not_found"


def test_out_of_order_event_is_ignored_not_applied(client, products):
    client.post("/orders", json=order_payload(email="x@decline.test"))  # ends FAILED
    response = signed_post(client, _event("evt-4", "shipment.delivered", order_ref="SHOP-1001"))
    assert response.status_code == 202
    assert response.json()["reason"] == "invalid_transition"
    assert client.get("/orders?status=failed").json()["total"] == 1


def test_in_transit_event_is_logged_without_changing_status(client, products):
    order_id, _ = _shipped_order(client)
    response = signed_post(client, _event("evt-5", "shipment.in_transit", order_ref="SHOP-1001"))
    assert response.json()["order_status"] == "shipped"
    types = [e["event_type"] for e in client.get(f"/orders/{order_id}").json()["events"]]
    assert types[-1] == "shipment.in_transit"


def test_cancel_event_refunds_and_restocks(client, products, partner):
    partner.fail_next("shipment", times=3)  # keep the order PAID so it is cancellable
    body = order_payload(items=[{"sku": "MOUS-002", "quantity": 2}])
    client.post("/orders", json=body)
    assert get_stock(client, "MOUS-002") == 48
    response = signed_post(client, _event("evt-6", "order.cancelled", order_ref="SHOP-1001", reason="fraud check"))
    assert response.json()["order_status"] == "cancelled"
    assert partner.calls["refund"] == 1
    assert get_stock(client, "MOUS-002") == 50


def test_failed_refund_keeps_event_retryable(client, products, partner):
    """If the refund API is down we answer with an error and do NOT mark the event processed."""
    partner.fail_next("shipment", times=3)
    client.post("/orders", json=order_payload(items=[{"sku": "MOUS-002", "quantity": 1}]))

    original = partner.handle

    def refund_down(method, path, body, key):
        if path.endswith("/refunds"):
            return 503, {"error": "down"}
        return original(method, path, body, key)

    partner.handle = refund_down
    event = _event("evt-7", "order.cancelled", order_ref="SHOP-1001")
    assert signed_post(client, event).status_code == 502
    assert client.get("/orders/1").json()["status"] == "paid"  # untouched

    partner.handle = original  # refund API is back; the sender retries the same event
    retry = signed_post(client, event)
    assert retry.status_code == 200 and retry.json()["order_status"] == "cancelled"


def test_invalid_payloads_are_rejected(client, products):
    assert signed_post(client, {"event_id": "evt-8", "event_type": "shipment.exploded", "data": {"order_ref": "A-1"}}).status_code == 422
    no_reference = signed_post(client, {"event_id": "evt-9", "event_type": "shipment.delivered", "data": {}})
    assert no_reference.status_code == 422
    assert no_reference.json()["error"]["code"] == "invalid_webhook_payload"
