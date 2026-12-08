"""Shared fixtures.

Each test gets its own temporary SQLite file and a fresh app wired to an
in-process fake partner API (no network, no sleeping).
"""

import json

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.factory import create_app
from app.integrations.mock_services import MockPartnerService, build_mock_transport
from app.webhook_security import sign_payload

WEBHOOK_SECRET = "test-secret"


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,  # ignore any developer .env file
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        webhook_secret=WEBHOOK_SECRET,
        external_api_base_url="http://partner.test/mock",
        external_api_max_attempts=3,
        external_api_backoff_seconds=0,  # no waiting in tests
        automation_enabled=False,
        max_order_attempts=3,
        low_stock_threshold=5,
        llm_provider="none",
        anthropic_api_key="",
    )


@pytest.fixture
def partner() -> MockPartnerService:
    return MockPartnerService()


@pytest.fixture
def app(settings, partner):
    return create_app(settings, transport=build_mock_transport(partner), mock_partner=partner)


@pytest.fixture
def client(app):
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def container(app):
    return app.state.container


@pytest.fixture
def products(client):
    """Two products with plenty of stock."""
    created = {}
    for sku, name, price, stock in [("KEYB-001", "Mechanical Keyboard", 4999, 50), ("MOUS-002", "Wireless Mouse", 1999, 50)]:
        response = client.post("/products", json={"sku": sku, "name": name, "price_cents": price, "stock": stock})
        assert response.status_code == 201
        created[sku] = response.json()
    return created


def order_payload(external_id="SHOP-1001", email="alice@example.com", items=None, name="Alice Smith"):
    return {
        "external_id": external_id,
        "customer_name": name,
        "customer_email": email,
        "items": items if items is not None else [{"sku": "KEYB-001", "quantity": 2}, {"sku": "MOUS-002", "quantity": 1}],
    }


def signed_post(client, body: dict, secret: str = WEBHOOK_SECRET, signature: str | None = None):
    """POST a webhook with a valid (or overridden) signature over the exact bytes sent."""
    raw = json.dumps(body).encode()
    headers = {"Content-Type": "application/json", "X-Signature": signature or sign_payload(secret, raw)}
    return client.post("/webhooks/carrier", content=raw, headers=headers)


def get_stock(client, sku: str) -> int:
    return next(p["stock"] for p in client.get("/products").json() if p["sku"] == sku)
