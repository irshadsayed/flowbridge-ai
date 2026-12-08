import httpx
import pytest

from app.exceptions import ExternalRejectedError, ExternalServiceError, PaymentDeclinedError
from app.integrations.client import ExternalApiClient


def make_client(handler, attempts=3):
    sleeps: list[float] = []
    client = ExternalApiClient(
        "http://partner.test/mock",
        max_attempts=attempts,
        backoff_seconds=0.5,
        transport=httpx.MockTransport(handler),
        sleep=sleeps.append,
    )
    return client, sleeps


CHARGE = dict(order_ref="O-1", amount_cents=500, currency="USD", customer_email="a@b.co")


def test_retries_503_then_succeeds_with_exponential_backoff():
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(503) if len(calls) < 3 else httpx.Response(201, json={"reference": "pay_1"})

    client, sleeps = make_client(handler)
    assert client.charge_payment(**CHARGE).reference == "pay_1"
    assert len(calls) == 3
    assert sleeps == [0.5, 1.0]


def test_gives_up_after_max_attempts():
    client, sleeps = make_client(lambda request: httpx.Response(500))
    with pytest.raises(ExternalServiceError) as excinfo:
        client.charge_payment(**CHARGE)
    assert excinfo.value.details["attempts"] == 3
    assert len(sleeps) == 2  # no sleep after the final attempt


def test_timeouts_and_connection_errors_are_retried():
    calls = []

    def handler(request):
        calls.append(1)
        if len(calls) == 1:
            raise httpx.ConnectTimeout("slow")
        if len(calls) == 2:
            raise httpx.ConnectError("refused")
        return httpx.Response(201, json={"reference": "pay_2"})

    client, _ = make_client(handler)
    assert client.charge_payment(**CHARGE).reference == "pay_2"
    assert len(calls) == 3


def test_client_errors_are_not_retried():
    calls = []

    def handler(request):
        calls.append(1)
        return httpx.Response(422, json={"error": "invalid_request"})

    client, sleeps = make_client(handler)
    with pytest.raises(ExternalRejectedError):
        client.create_shipment(order_ref="O-1", customer_email="a@b.co", items=[{"sku": "A", "quantity": 1}])
    assert len(calls) == 1 and sleeps == []


def test_402_becomes_payment_declined():
    client, _ = make_client(lambda request: httpx.Response(402, json={"error": "card_declined"}))
    with pytest.raises(PaymentDeclinedError):
        client.charge_payment(**CHARGE)


def test_idempotency_key_is_sent_and_stable_across_retries():
    seen = []

    def handler(request):
        seen.append(request.headers["Idempotency-Key"])
        return httpx.Response(503) if len(seen) == 1 else httpx.Response(201, json={"reference": "pay_3"})

    client, _ = make_client(handler)
    client.charge_payment(**CHARGE)
    assert seen == ["charge-O-1", "charge-O-1"]


def test_requests_are_sent_to_the_configured_base_url():
    captured = []

    def handler(request):
        captured.append(str(request.url))
        return httpx.Response(201, json={"tracking_number": "TRK-1", "carrier": "X"})

    client, _ = make_client(handler)
    result = client.create_shipment(order_ref="O-1", customer_email="a@b.co", items=[{"sku": "A", "quantity": 1}])
    assert result.tracking_number == "TRK-1"
    assert captured == ["http://partner.test/mock/shipments"]
