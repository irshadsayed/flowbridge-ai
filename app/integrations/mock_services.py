"""Simulated partner services (payment gateway + carrier).

These stand in for real third-party APIs so the project runs with no accounts
or keys. The same logic is exposed two ways:
  * as a FastAPI router under `/mock/...` (used when you run the server), and
  * as an in-process httpx transport (used by the automated tests).

Behaviour is driven by the customer's e-mail domain so you can demo failures:

  *@decline.test  -> payment is declined (HTTP 402)
  *@flaky.test    -> first 2 calls to each partner endpoint fail with HTTP 503 (client retries recover)
  *@outage.test   -> first 3 calls fail with HTTP 503 (client gives up; the automation job recovers)
  anything else   -> success
"""

import re
from collections import Counter
from typing import Any
from uuid import uuid4

import httpx
from fastapi import APIRouter, Body, Header, Request
from fastapi.responses import JSONResponse

FAILURES_BY_DOMAIN = {"flaky.test": 2, "outage.test": 3}


class MockPartnerService:
    def __init__(self) -> None:
        self.charges: dict[str, dict] = {}       # idempotency key -> result
        self.refunds: dict[str, dict] = {}
        self.shipments: dict[str, dict] = {}
        self.calls: Counter[str] = Counter()     # how many HTTP calls each endpoint received
        self._failures_served: Counter[tuple[str, str]] = Counter()
        self._forced_failures: Counter[str] = Counter()

    def fail_next(self, kind: str, times: int = 1) -> None:
        """Test helper: make the next `times` calls to `kind` ("charge" | "shipment") return HTTP 503."""
        self._forced_failures[kind] += times

    # ----------------------------------------------------------- dispatcher
    def handle(self, method: str, path: str, body: dict[str, Any], idempotency_key: str | None) -> tuple[int, dict]:
        if method == "POST" and path == "/payments/charges":
            return self._charge(body, idempotency_key)
        match = re.fullmatch(r"/payments/charges/([\w-]+)/refunds", path)
        if method == "POST" and match:
            return self._refund(match.group(1), idempotency_key)
        if method == "POST" and path == "/shipments":
            return self._ship(body, idempotency_key)
        return 404, {"error": "not_found"}

    # ------------------------------------------------------------- handlers
    def _injected_failure(self, kind: str, body: dict) -> tuple[int, dict] | None:
        if self._forced_failures[kind] > 0:
            self._forced_failures[kind] -= 1
            return 503, {"error": "service_unavailable"}
        domain = str(body.get("customer_email", "")).rpartition("@")[2].lower()
        limit = FAILURES_BY_DOMAIN.get(domain, 0)
        key = (kind, str(body.get("order_ref")))
        if self._failures_served[key] < limit:
            self._failures_served[key] += 1
            return 503, {"error": "service_unavailable"}
        return None

    def _charge(self, body: dict, key: str | None) -> tuple[int, dict]:
        self.calls["charge"] += 1
        if not body.get("order_ref") or not isinstance(body.get("amount_cents"), int) or body["amount_cents"] <= 0:
            return 422, {"error": "invalid_request"}
        if key and key in self.charges:  # replay of an earlier request: same answer, no second charge
            return 200, self.charges[key]
        if failure := self._injected_failure("charge", body):
            return failure
        if str(body.get("customer_email", "")).lower().endswith("@decline.test"):
            return 402, {"error": "card_declined"}
        result = {"reference": f"pay_{uuid4().hex[:12]}", "status": "succeeded", "amount_cents": body["amount_cents"]}
        if key:
            self.charges[key] = result
        return 201, result

    def _refund(self, reference: str, key: str | None) -> tuple[int, dict]:
        self.calls["refund"] += 1
        if reference not in {c["reference"] for c in self.charges.values()}:
            return 404, {"error": "charge_not_found"}
        if key and key in self.refunds:
            return 200, self.refunds[key]
        result = {"refund_reference": f"re_{uuid4().hex[:12]}", "status": "refunded"}
        if key:
            self.refunds[key] = result
        return 201, result

    def _ship(self, body: dict, key: str | None) -> tuple[int, dict]:
        self.calls["shipment"] += 1
        if not body.get("order_ref") or not body.get("items"):
            return 422, {"error": "invalid_request"}
        if key and key in self.shipments:
            return 200, self.shipments[key]
        if failure := self._injected_failure("shipment", body):
            return failure
        result = {"tracking_number": f"TRK-{uuid4().hex[:10].upper()}", "carrier": "MockExpress"}
        if key:
            self.shipments[key] = result
        return 201, result


def build_mock_transport(service: MockPartnerService, prefix: str = "/mock") -> httpx.MockTransport:
    """An in-process httpx transport that routes requests straight to `service` (no network)."""
    import json as _json

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix(prefix)
        body = _json.loads(request.content or b"{}")
        status, payload = service.handle(request.method, path, body, request.headers.get("Idempotency-Key"))
        return httpx.Response(status, json=payload)

    return httpx.MockTransport(handler)


# ----------------------------------------------------------------- HTTP API
router = APIRouter(prefix="/mock", tags=["mock partner services (simulation)"])


def _service(request: Request) -> MockPartnerService:
    return request.app.state.container.mock_partner


def _respond(result: tuple[int, dict]) -> JSONResponse:
    return JSONResponse(status_code=result[0], content=result[1])


@router.post("/payments/charges", summary="Simulated payment gateway: create a charge")
def mock_charge(request: Request, body: dict[str, Any] = Body(...), idempotency_key: str | None = Header(default=None)):
    return _respond(_service(request).handle("POST", "/payments/charges", body, idempotency_key))


@router.post("/payments/charges/{reference}/refunds", summary="Simulated payment gateway: refund a charge")
def mock_refund(reference: str, request: Request, idempotency_key: str | None = Header(default=None)):
    return _respond(_service(request).handle("POST", f"/payments/charges/{reference}/refunds", {}, idempotency_key))


@router.post("/shipments", summary="Simulated carrier: create a shipment")
def mock_shipment(request: Request, body: dict[str, Any] = Body(...), idempotency_key: str | None = Header(default=None)):
    return _respond(_service(request).handle("POST", "/shipments", body, idempotency_key))
