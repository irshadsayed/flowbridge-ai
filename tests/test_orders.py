from tests.conftest import get_stock, order_payload


def test_order_is_accepted_then_processed_in_background(client, products, partner):
    response = client.post("/orders", json=order_payload())
    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "pending"  # the response is returned before processing
    assert body["total_cents"] == 2 * 4999 + 1999  # computed server-side from catalog prices

    # TestClient runs background tasks before returning control, so the order is already done.
    order = client.get(f"/orders/{body['id']}").json()
    assert order["status"] == "shipped"
    assert order["payment_reference"].startswith("pay_")
    assert order["tracking_number"].startswith("TRK-")
    assert [e["event_type"] for e in order["events"]] == ["order.created", "order.processing", "order.paid", "order.shipped"]
    assert partner.calls["charge"] == 1 and partner.calls["shipment"] == 1


def test_stock_is_reserved_when_order_is_processed(client, products):
    client.post("/orders", json=order_payload())
    assert get_stock(client, "KEYB-001") == 48
    assert get_stock(client, "MOUS-002") == 49


def test_duplicate_external_id_is_rejected(client, products, partner):
    assert client.post("/orders", json=order_payload()).status_code == 202
    response = client.post("/orders", json=order_payload())
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "order_exists"
    assert partner.calls["charge"] == 1  # the duplicate was never processed


def test_unknown_sku_is_rejected(client, products):
    response = client.post("/orders", json=order_payload(items=[{"sku": "NOPE-999", "quantity": 1}]))
    assert response.status_code == 422
    assert response.json()["error"]["code"] == "unknown_sku"


def test_insufficient_stock_is_rejected_up_front(client, products):
    response = client.post("/orders", json=order_payload(items=[{"sku": "KEYB-001", "quantity": 51}]))
    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "insufficient_stock"
    assert error["details"][0] == {"sku": "KEYB-001", "requested": 51, "available": 50}


def test_order_validation(client, products):
    assert client.post("/orders", json=order_payload(email="not-an-email")).status_code == 422
    assert client.post("/orders", json=order_payload(items=[])).status_code == 422
    assert client.post("/orders", json=order_payload(items=[{"sku": "KEYB-001", "quantity": 0}])).status_code == 422
    dup = [{"sku": "KEYB-001", "quantity": 1}, {"sku": "KEYB-001", "quantity": 1}]
    assert client.post("/orders", json=order_payload(items=dup)).status_code == 422
    assert client.post("/orders", json={**order_payload(), "external_id": "x"}).status_code == 422


def test_list_orders_with_filter_and_pagination(client, products):
    for i in range(3):
        client.post("/orders", json=order_payload(external_id=f"SHOP-{2000 + i}", items=[{"sku": "MOUS-002", "quantity": 1}]))
    client.post("/orders", json=order_payload(external_id="SHOP-2999", email="x@decline.test", items=[{"sku": "MOUS-002", "quantity": 1}]))

    everything = client.get("/orders").json()
    assert everything["total"] == 4
    assert everything["items"][0]["external_id"] == "SHOP-2999"  # newest first

    assert client.get("/orders?status=shipped").json()["total"] == 3
    assert client.get("/orders?status=failed").json()["total"] == 1
    page = client.get("/orders?limit=2&offset=2").json()
    assert len(page["items"]) == 2 and page["total"] == 4
    assert client.get("/orders?status=bogus").status_code == 422


def test_get_missing_order_is_404(client):
    assert client.get("/orders/12345").json()["error"]["code"] == "order_not_found"


def test_update_customer_details_only_before_shipping(client, products, partner):
    # An order that is stuck in PROCESSING (payment API down) can still be edited ...
    stuck = client.post("/orders", json=order_payload(external_id="SHOP-3001", email="z@outage.test")).json()
    assert client.get(f"/orders/{stuck['id']}").json()["status"] == "processing"
    patched = client.patch(f"/orders/{stuck['id']}", json={"customer_name": "Zed Zimmer"})
    assert patched.status_code == 200 and patched.json()["customer_name"] == "Zed Zimmer"

    # ... but a shipped order cannot.
    shipped = client.post("/orders", json=order_payload(external_id="SHOP-3002")).json()
    response = client.patch(f"/orders/{shipped['id']}", json={"customer_name": "Too Late"})
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "order_not_editable"


def test_cancel_paid_order_refunds_and_restocks(client, products, partner):
    # Payment succeeds but the carrier is down for the whole first attempt -> order stays PAID.
    partner.fail_next("shipment", times=3)
    body = order_payload(external_id="SHOP-4002", items=[{"sku": "MOUS-002", "quantity": 1}])
    order = client.post("/orders", json=body).json()
    assert client.get(f"/orders/{order['id']}").json()["status"] == "paid"
    stock_while_reserved = get_stock(client, "MOUS-002")

    cancelled = client.post(f"/orders/{order['id']}/cancel", json={"reason": "customer asked"})
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert partner.calls["refund"] == 1
    assert get_stock(client, "MOUS-002") == stock_while_reserved + 1


def test_shipped_order_cannot_be_cancelled(client, products):
    order = client.post("/orders", json=order_payload(external_id="SHOP-4001")).json()
    response = client.post(f"/orders/{order['id']}/cancel")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "invalid_status_transition"


def test_delete_only_terminal_orders(client, products):
    ok = client.post("/orders", json=order_payload(external_id="SHOP-5001")).json()
    assert client.delete(f"/orders/{ok['id']}").status_code == 409  # shipped

    failed = client.post("/orders", json=order_payload(external_id="SHOP-5002", email="d@decline.test")).json()
    assert client.get(f"/orders/{failed['id']}").json()["status"] == "failed"
    assert client.delete(f"/orders/{failed['id']}").status_code == 204
    assert client.get(f"/orders/{failed['id']}").status_code == 404
