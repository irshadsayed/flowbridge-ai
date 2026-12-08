"""REST client for the partner APIs (payments + shipping).

Design points:
  * One place for timeouts, retries and error translation.
  * Retries only *transient* failures (network errors, timeouts, 429/5xx) with
    exponential backoff. Permanent 4xx responses are NOT retried.
  * Every write carries an `Idempotency-Key`, so a retry can never double-charge.
  * The httpx transport is injectable, which makes the client trivial to test.
"""

import logging
import time
from dataclasses import dataclass
from typing import Any, Callable

import httpx

from app.exceptions import ExternalRejectedError, ExternalServiceError, PaymentDeclinedError

logger = logging.getLogger(__name__)

RETRYABLE_STATUS = {429, 500, 502, 503, 504}


@dataclass(frozen=True)
class PaymentResult:
    reference: str


@dataclass(frozen=True)
class ShipmentResult:
    tracking_number: str
    carrier: str


class ExternalApiClient:
    def __init__(
        self,
        base_url: str,
        *,
        timeout: float = 5.0,
        max_attempts: int = 3,
        backoff_seconds: float = 0.5,
        transport: httpx.BaseTransport | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self.max_attempts = max(1, max_attempts)
        self.backoff_seconds = backoff_seconds
        self._sleep = sleep
        self._client = httpx.Client(base_url=base_url, timeout=timeout, transport=transport)

    def close(self) -> None:
        self._client.close()

    # ------------------------------------------------------------ public API
    def charge_payment(self, *, order_ref: str, amount_cents: int, currency: str, customer_email: str) -> PaymentResult:
        body = {"order_ref": order_ref, "amount_cents": amount_cents, "currency": currency, "customer_email": customer_email}
        try:
            data = self._request("POST", "/payments/charges", json=body, idempotency_key=f"charge-{order_ref}")
        except ExternalRejectedError as exc:
            if exc.details and exc.details.get("status_code") == 402:
                raise PaymentDeclinedError("Payment was declined", details=exc.details) from exc
            raise
        return PaymentResult(reference=data["reference"])

    def refund_payment(self, *, payment_reference: str) -> None:
        self._request(
            "POST",
            f"/payments/charges/{payment_reference}/refunds",
            json={},
            idempotency_key=f"refund-{payment_reference}",
        )

    def create_shipment(self, *, order_ref: str, customer_email: str, items: list[dict[str, Any]]) -> ShipmentResult:
        body = {"order_ref": order_ref, "customer_email": customer_email, "items": items}
        data = self._request("POST", "/shipments", json=body, idempotency_key=f"ship-{order_ref}")
        return ShipmentResult(tracking_number=data["tracking_number"], carrier=data.get("carrier", "unknown"))

    # ---------------------------------------------------------------- engine
    def _request(self, method: str, path: str, *, json: dict | None = None, idempotency_key: str | None = None) -> dict:
        headers = {"Idempotency-Key": idempotency_key} if idempotency_key else {}
        last_error = "unknown error"

        for attempt in range(1, self.max_attempts + 1):
            try:
                response = self._client.request(method, path, json=json, headers=headers)
            except httpx.TransportError as exc:  # connection errors AND timeouts
                last_error = f"{type(exc).__name__}: {exc}"
            else:
                if response.status_code < 400:
                    return response.json()
                if response.status_code not in RETRYABLE_STATUS:
                    raise ExternalRejectedError(
                        f"{method} {path} rejected with HTTP {response.status_code}",
                        details={"status_code": response.status_code, "body": _safe_json(response)},
                    )
                last_error = f"HTTP {response.status_code}"

            logger.warning(
                "external_call_failed",
                extra={"method": method, "path": path, "attempt": attempt, "max_attempts": self.max_attempts, "error": last_error},
            )
            if attempt < self.max_attempts:
                self._sleep(self.backoff_seconds * 2 ** (attempt - 1))

        raise ExternalServiceError(
            f"{method} {path} failed after {self.max_attempts} attempts ({last_error})",
            details={"attempts": self.max_attempts, "last_error": last_error},
        )


def _safe_json(response: httpx.Response) -> Any:
    try:
        return response.json()
    except ValueError:
        return response.text[:200]
