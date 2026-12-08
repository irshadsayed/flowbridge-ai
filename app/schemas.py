"""Pydantic schemas: request validation and response shapes."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.models import OrderStatus

SKU_PATTERN = r"^[A-Z0-9][A-Z0-9-]{2,31}$"
EXTERNAL_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{2,63}$"
# Deliberately simple (no extra dependency, accepts test domains such as decline.test).
EMAIL_PATTERN = r"^[^@\s]+@[^@\s]+\.[^@\s]+$"


class _Base(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)


# ---------------------------------------------------------------- products
class ProductCreate(_Base):
    sku: str = Field(pattern=SKU_PATTERN, examples=["KEYB-001"])
    name: str = Field(min_length=1, max_length=120)
    price_cents: int = Field(gt=0, le=10_000_000, description="Price in cents", examples=[4999])
    stock: int = Field(ge=0, le=1_000_000, default=0)


class ProductUpdate(_Base):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    price_cents: int | None = Field(default=None, gt=0, le=10_000_000)
    stock: int | None = Field(default=None, ge=0, le=1_000_000)


class ProductOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    sku: str
    name: str
    price_cents: int
    stock: int
    created_at: datetime
    updated_at: datetime


# ------------------------------------------------------------------ orders
class OrderItemIn(_Base):
    sku: str = Field(pattern=SKU_PATTERN)
    quantity: int = Field(ge=1, le=100)


class OrderCreate(_Base):
    external_id: str = Field(pattern=EXTERNAL_ID_PATTERN, description="Order id in the upstream shop", examples=["SHOP-1001"])
    customer_name: str = Field(min_length=1, max_length=120)
    customer_email: str = Field(pattern=EMAIL_PATTERN, max_length=254)
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    items: list[OrderItemIn] = Field(min_length=1, max_length=50)

    @field_validator("customer_email")
    @classmethod
    def _lower_email(cls, value: str) -> str:
        return value.lower()

    @model_validator(mode="after")
    def _no_duplicate_skus(self) -> "OrderCreate":
        skus = [item.sku for item in self.items]
        if len(skus) != len(set(skus)):
            raise ValueError("each SKU may appear only once; increase quantity instead")
        return self


class OrderUpdate(_Base):
    customer_name: str | None = Field(default=None, min_length=1, max_length=120)
    customer_email: str | None = Field(default=None, pattern=EMAIL_PATTERN, max_length=254)

    @field_validator("customer_email")
    @classmethod
    def _lower_email(cls, value: str | None) -> str | None:
        return value.lower() if value else value


class CancelRequest(_Base):
    reason: str = Field(default="cancelled by operator", max_length=200)


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    sku: str
    product_name: str
    quantity: int
    unit_price_cents: int


class OrderEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    event_type: str
    from_status: str | None
    to_status: str | None
    message: str
    created_at: datetime


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    external_id: str
    customer_name: str
    customer_email: str
    status: OrderStatus
    currency: str
    total_cents: int
    payment_reference: str | None
    tracking_number: str | None
    failure_reason: str | None
    items: list[OrderItemOut]
    created_at: datetime
    updated_at: datetime


class OrderDetail(OrderOut):
    events: list[OrderEventOut]


class OrderPage(BaseModel):
    items: list[OrderOut]
    total: int
    limit: int
    offset: int


class CustomerMessageOut(BaseModel):
    order_id: int
    message: str
    source: Literal["llm", "template"]


# ---------------------------------------------------------------- webhooks
WebhookEventType = Literal["shipment.in_transit", "shipment.delivered", "order.cancelled"]


class WebhookData(BaseModel):
    order_ref: str | None = Field(default=None, description="The order's external_id")
    tracking_number: str | None = None
    reason: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _needs_a_reference(self) -> "WebhookData":
        if not (self.order_ref or self.tracking_number):
            raise ValueError("provide order_ref or tracking_number")
        return self


class WebhookPayload(BaseModel):
    event_id: str = Field(min_length=3, max_length=100)
    event_type: WebhookEventType
    data: WebhookData


class WebhookResult(BaseModel):
    status: Literal["processed", "duplicate", "ignored"]
    event_id: str
    reason: str | None = None
    order_status: OrderStatus | None = None


class WebhookEventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: int
    event_id: str
    event_type: str
    processed: bool
    outcome: str | None
    error: str | None
    received_at: datetime
    processed_at: datetime | None


# -------------------------------------------------------------- automation
class AutomationReport(BaseModel):
    retried_processing: int = 0
    retried_shipping: int = 0
    needs_attention: list[int] = []
    low_stock_skus: list[str] = []
    errors: int = 0


class ErrorBody(BaseModel):
    code: str
    message: str
    details: Any = None
    request_id: str | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody
