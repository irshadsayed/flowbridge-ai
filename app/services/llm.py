"""Optional LLM integration: friendly customer status messages.

* Provider and key come from environment variables (LLM_PROVIDER, ANTHROPIC_API_KEY).
* With no key configured - or if the API call fails for any reason - we fall back to a
  deterministic template. The workflow never depends on the LLM being available.
* Privacy: only the first name, status, item names and tracking number are sent to the
  model. The e-mail address and payment reference are deliberately left out.
"""

import logging

import httpx

from app.config import Settings
from app.models import Order, OrderStatus
from app.schemas import CustomerMessageOut

logger = logging.getLogger(__name__)

ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"

STATUS_TEXT = {
    OrderStatus.PENDING: "We have received your order and will start processing it shortly.",
    OrderStatus.PROCESSING: "We are processing your order and confirming payment.",
    OrderStatus.PAID: "Your payment is confirmed and we are preparing your shipment.",
    OrderStatus.SHIPPED: "Your order is on its way.",
    OrderStatus.DELIVERED: "Your order has been delivered. We hope you enjoy it!",
    OrderStatus.CANCELLED: "Your order was cancelled. Any payment will be refunded.",
    OrderStatus.FAILED: "We could not complete your order. No further action is needed from you right now.",
}

SYSTEM_PROMPT = (
    "You write short, friendly, factual customer-service updates for an online shop. "
    "Use at most 3 sentences. Only state facts given to you. Never invent delivery dates or promises."
)


def _order_facts(order: Order) -> str:
    items = ", ".join(f"{i.quantity} x {i.product_name}" for i in order.items)
    lines = [
        f"Customer first name: {order.customer_name.split()[0]}",
        f"Order reference: {order.external_id}",
        f"Status: {order.status.value}",
        f"Items: {items}",
    ]
    if order.tracking_number:
        lines.append(f"Tracking number: {order.tracking_number}")
    return "\n".join(lines)


def template_message(order: Order) -> str:
    first_name = order.customer_name.split()[0]
    text = f"Hi {first_name}, update on order {order.external_id}: {STATUS_TEXT[order.status]}"
    if order.tracking_number and order.status in (OrderStatus.SHIPPED, OrderStatus.DELIVERED):
        text += f" Tracking number: {order.tracking_number}."
    return text


class MessageGenerator:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        self._transport = transport

    @property
    def llm_enabled(self) -> bool:
        return self.settings.llm_provider == "anthropic" and bool(self.settings.anthropic_api_key)

    def customer_message(self, order: Order) -> CustomerMessageOut:
        if self.llm_enabled:
            try:
                return CustomerMessageOut(order_id=order.id, message=self._call_llm(order), source="llm")
            except Exception as exc:  # network, auth, bad payload ... always degrade gracefully
                logger.warning("llm_failed_using_template", extra={"order_id": order.id, "error": type(exc).__name__})
        return CustomerMessageOut(order_id=order.id, message=template_message(order), source="template")

    def _call_llm(self, order: Order) -> str:
        with httpx.Client(timeout=self.settings.llm_timeout_seconds, transport=self._transport) as client:
            response = client.post(
                ANTHROPIC_URL,
                headers={
                    "x-api-key": self.settings.anthropic_api_key,
                    "anthropic-version": "2023-06-01",
                    "content-type": "application/json",
                },
                json={
                    "model": self.settings.llm_model,
                    "max_tokens": 300,
                    "system": SYSTEM_PROMPT,
                    "messages": [{"role": "user", "content": f"Write the update for this order:\n{_order_facts(order)}"}],
                },
            )
            response.raise_for_status()
            text = response.json()["content"][0]["text"].strip()
        if not text:
            raise ValueError("empty LLM response")
        return text
