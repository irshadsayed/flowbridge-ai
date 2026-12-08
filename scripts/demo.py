"""End-to-end demo against a RUNNING server.

    1) uvicorn app.main:app            (in one terminal)
    2) python scripts/demo.py          (in another)

It walks through the scenarios worth showing in an interview:
  A  happy path            -> shipped
  B  declined payment      -> failed, stock restored
  C  flaky partner API     -> client retries recover
  D  partner outage        -> order waits, automation job recovers it
  E  signed webhook        -> delivered; replay is idempotent; bad signature is rejected
  F  customer message      -> template (or LLM when configured)
"""

import json
import sys
import time
import uuid

import httpx

from app.config import get_settings
from app.webhook_security import sign_payload

BASE_URL = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
RUN = uuid.uuid4().hex[:6].upper()  # keeps order ids unique across repeated runs

client = httpx.Client(base_url=BASE_URL, timeout=30)
secret = get_settings().webhook_secret


def title(text: str) -> None:
    print(f"\n=== {text} " + "=" * max(0, 70 - len(text)))


def show(order: dict) -> None:
    print(f"  order {order['external_id']}: status={order['status']}"
          + (f" tracking={order['tracking_number']}" if order.get("tracking_number") else "")
          + (f" failure_reason={order['failure_reason']}" if order.get("failure_reason") else ""))


def submit(suffix: str, email: str, items: list[dict]) -> dict:
    body = {"external_id": f"DEMO-{RUN}-{suffix}", "customer_name": "Demo Customer", "customer_email": email, "items": items}
    response = client.post("/orders", json=body)
    response.raise_for_status()
    print(f"  POST /orders -> {response.status_code} (status in response: {response.json()['status']})")
    return response.json()


def wait_for(order_id: int, statuses: set[str], timeout: float = 20, until=None) -> dict:
    """Poll until the order reaches one of `statuses` (or `until(order)` is true)."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        order = client.get(f"/orders/{order_id}").json()
        if order["status"] in statuses or (until and until(order)):
            return order
        time.sleep(0.3)
    return order


def send_webhook(event: dict, signature: str | None = None) -> httpx.Response:
    raw = json.dumps(event).encode()
    return client.post("/webhooks/carrier", content=raw, headers={"Content-Type": "application/json", "X-Signature": signature or sign_payload(secret, raw)})


def main() -> None:
    title("0. Health check")
    print(" ", client.get("/health").json())

    title("1. Seed the product catalogue")
    for sku, name, price in [("KEYB-001", "Mechanical Keyboard", 4999), ("MOUS-002", "Wireless Mouse", 1999)]:
        response = client.post("/products", json={"sku": sku, "name": name, "price_cents": price, "stock": 100})
        if response.status_code == 409:  # already exists from an earlier run: just top the stock up
            product = next(p for p in client.get("/products").json() if p["sku"] == sku)
            client.patch(f"/products/{product['id']}", json={"stock": 100})
        print(f"  {sku}: ready")

    items = [{"sku": "KEYB-001", "quantity": 1}, {"sku": "MOUS-002", "quantity": 2}]

    title("A. Happy path: accepted (202) immediately, processed in the background")
    order_a = submit("A", "alice@example.com", items)
    show(wait_for(order_a["id"], {"shipped", "failed"}))

    title("B. Declined payment (customer e-mail @decline.test)")
    order_b = submit("B", "bob@decline.test", items)
    show(wait_for(order_b["id"], {"failed"}))

    title("C. Flaky partner API (@flaky.test): the client retries with backoff and succeeds")
    order_c = submit("C", "carol@flaky.test", items)
    show(wait_for(order_c["id"], {"shipped", "failed"}))

    title("D. Partner outage (@outage.test): order waits, then the automation job recovers it")
    order_d = submit("D", "dave@outage.test", items)
    show(wait_for(order_d["id"], {"shipped", "failed"}, until=lambda o: o["failure_reason"] is not None))
    for run in (1, 2):  # cycle 1 recovers the payment, cycle 2 recovers the shipment
        print(f"  POST /automation/run?min_age_seconds=0   (cycle {run})")
        print("  report:", client.post("/automation/run", params={"min_age_seconds": 0}).json())
        current = client.get(f"/orders/{order_d['id']}").json()
        show(current)
        if current["status"] == "shipped":
            break

    title("E. Webhooks")
    event = {"event_id": f"evt-{RUN}-1", "event_type": "shipment.delivered", "data": {"order_ref": order_a["external_id"]}}
    first = send_webhook(event)
    print(f"  valid signature   -> {first.status_code} {first.json()['status']} (order now: {first.json()['order_status']})")
    replay = send_webhook(event)
    print(f"  same event again  -> {replay.status_code} {replay.json()['status']}  (idempotent)")
    forged = send_webhook({**event, "event_id": f"evt-{RUN}-2"}, signature="sha256=" + "0" * 64)
    print(f"  forged signature  -> {forged.status_code} {forged.json()['error']['code']}")

    title("F. Customer-friendly status message")
    message = client.get(f"/orders/{order_a['id']}/customer-message").json()
    print(f"  [{message['source']}] {message['message']}")

    title("Audit trail for order A")
    for event in client.get(f"/orders/{order_a['id']}").json()["events"]:
        print(f"  {event['created_at']}  {event['event_type']:<18} {event['message']}")
    print("\nDone. Interactive docs: " + BASE_URL + "/docs")


if __name__ == "__main__":
    main()
