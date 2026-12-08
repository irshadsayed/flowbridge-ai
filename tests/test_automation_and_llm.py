import json

import httpx

from app.config import Settings
from app.models import Order, OrderItem, OrderStatus
from app.services.automation import run_automation_cycle
from app.services.llm import MessageGenerator
from tests.conftest import order_payload


# ------------------------------------------------------------- automation
def test_automation_reports_low_stock(client, products, container):
    client.patch(f"/products/{products['MOUS-002']['id']}", json={"stock": 3})
    report = run_automation_cycle(container.session_factory, container.gateway, container.settings)
    assert report.low_stock_skus == ["MOUS-002"]


def test_automation_endpoint(client, products):
    client.post("/orders", json=order_payload(email="dave@outage.test"))
    response = client.post("/automation/run?min_age_seconds=0")
    assert response.status_code == 200
    body = response.json()
    assert body["retried_processing"] == 1
    assert body["errors"] == 0
    assert client.post("/automation/run?min_age_seconds=-1").status_code == 422


# -------------------------------------------------------------------- LLM
def _order() -> Order:
    order = Order(
        id=1, external_id="SHOP-1", customer_name="Alice Smith", customer_email="alice@example.com",
        status=OrderStatus.SHIPPED, total_cents=100, tracking_number="TRK-ABC", payment_reference="pay_secret",
    )
    order.items = [OrderItem(sku="KEYB-001", product_name="Mechanical Keyboard", quantity=1, unit_price_cents=100)]
    return order


def _settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_template_is_used_when_no_llm_is_configured():
    result = MessageGenerator(_settings()).customer_message(_order())
    assert result.source == "template"
    assert "Alice" in result.message and "TRK-ABC" in result.message


def test_llm_is_used_when_configured_and_pii_is_not_sent():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["headers"] = request.headers
        captured["body"] = json.loads(request.content)
        return httpx.Response(200, json={"content": [{"type": "text", "text": "Good news Alice - your keyboard shipped!"}]})

    generator = MessageGenerator(
        _settings(llm_provider="anthropic", anthropic_api_key="test-key"), transport=httpx.MockTransport(handler)
    )
    result = generator.customer_message(_order())

    assert result.source == "llm" and "keyboard shipped" in result.message
    assert captured["headers"]["x-api-key"] == "test-key"
    prompt = json.dumps(captured["body"])
    assert "alice@example.com" not in prompt and "pay_secret" not in prompt  # PII stays out of the prompt
    assert "Mechanical Keyboard" in prompt


def test_llm_failure_falls_back_to_template():
    generator = MessageGenerator(
        _settings(llm_provider="anthropic", anthropic_api_key="test-key"),
        transport=httpx.MockTransport(lambda request: httpx.Response(500)),
    )
    assert generator.customer_message(_order()).source == "template"


def test_provider_without_key_uses_template():
    assert MessageGenerator(_settings(llm_provider="anthropic")).llm_enabled is False


def test_customer_message_endpoint(client, products):
    order = client.post("/orders", json=order_payload()).json()
    response = client.get(f"/orders/{order['id']}/customer-message")
    assert response.status_code == 200
    assert response.json()["source"] == "template"
    assert client.get("/orders/999/customer-message").status_code == 404
