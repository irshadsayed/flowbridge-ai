import json
import logging

from fastapi.testclient import TestClient

from app.factory import create_app
from app.logging_config import JsonFormatter


def test_health_reports_ok(client):
    response = client.get("/health")
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert body["database"] == "ok"
    assert body["llm"].startswith("disabled")


def test_every_response_carries_a_request_id(client):
    assert client.get("/health").headers["X-Request-ID"]
    assert client.get("/health", headers={"X-Request-ID": "abc-123"}).headers["X-Request-ID"] == "abc-123"


def test_unknown_route_uses_standard_error_shape(client):
    response = client.get("/nope")
    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "not_found"
    assert error["request_id"]


def test_validation_errors_are_readable(client):
    response = client.post("/products", json={"sku": "bad sku", "name": "", "price_cents": -5})
    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert {d["field"] for d in error["details"]} == {"sku", "name", "price_cents"}


def test_unhandled_exceptions_return_generic_500_without_leaking(app):
    @app.get("/boom")
    def boom():
        raise RuntimeError("secret internal detail")

    with TestClient(app, raise_server_exceptions=False) as test_client:
        response = test_client.get("/boom")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "internal_error"
    assert "secret" not in response.text


def test_json_formatter_emits_valid_json_with_extra_fields():
    record = logging.LogRecord("x", logging.INFO, __file__, 1, "order_shipped", (), None)
    record.order_id = 7
    parsed = json.loads(JsonFormatter().format(record))
    assert parsed["message"] == "order_shipped"
    assert parsed["order_id"] == 7
    assert parsed["level"] == "INFO"
    assert "timestamp" in parsed and "request_id" in parsed
