"""Plain database operations (Create / Read / Update / Delete).

No HTTP and no partner APIs in here - just data. Business workflow lives in
`app/services/`.
"""

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import schemas
from app.exceptions import ConflictError, NotFoundError, UnprocessableError
from app.models import Order, OrderEvent, OrderItem, OrderStatus, Product

# ---------------------------------------------------------------- products


def create_product(db: Session, data: schemas.ProductCreate) -> Product:
    product = Product(**data.model_dump())
    db.add(product)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise ConflictError(f"Product with SKU {data.sku} already exists", code="sku_exists") from None
    return product


def get_product(db: Session, product_id: int) -> Product:
    product = db.get(Product, product_id)
    if product is None:
        raise NotFoundError(f"Product {product_id} not found", code="product_not_found")
    return product


def list_products(db: Session) -> list[Product]:
    return list(db.scalars(select(Product).order_by(Product.id)))


def update_product(db: Session, product_id: int, data: schemas.ProductUpdate) -> Product:
    product = get_product(db, product_id)
    for field, value in data.model_dump(exclude_unset=True, exclude_none=True).items():
        setattr(product, field, value)
    db.commit()
    return product


def delete_product(db: Session, product_id: int) -> None:
    db.delete(get_product(db, product_id))
    db.commit()


# ------------------------------------------------------------------ orders


def create_order(db: Session, data: schemas.OrderCreate) -> Order:
    if db.scalar(select(Order.id).where(Order.external_id == data.external_id)):
        raise ConflictError(
            f"Order {data.external_id} already exists", code="order_exists"
        )

    skus = [item.sku for item in data.items]
    products = {p.sku: p for p in db.scalars(select(Product).where(Product.sku.in_(skus)))}

    unknown = [sku for sku in skus if sku not in products]
    if unknown:
        raise UnprocessableError("Unknown SKU(s) in order", code="unknown_sku", details={"skus": unknown})

    short = [
        {"sku": i.sku, "requested": i.quantity, "available": products[i.sku].stock}
        for i in data.items
        if products[i.sku].stock < i.quantity
    ]
    if short:
        raise ConflictError("Not enough stock", code="insufficient_stock", details=short)

    order = Order(
        external_id=data.external_id,
        customer_name=data.customer_name,
        customer_email=data.customer_email,
        currency=data.currency,
        status=OrderStatus.PENDING,
        total_cents=sum(products[i.sku].price_cents * i.quantity for i in data.items),
    )
    for item in data.items:
        product = products[item.sku]
        order.items.append(
            OrderItem(
                sku=product.sku,
                product_name=product.name,
                quantity=item.quantity,
                unit_price_cents=product.price_cents,  # price snapshot
            )
        )
    order.events.append(
        OrderEvent(event_type="order.created", to_status=OrderStatus.PENDING.value, message="Order accepted")
    )
    db.add(order)
    try:
        db.commit()
    except IntegrityError:  # two identical requests racing each other
        db.rollback()
        raise ConflictError(f"Order {data.external_id} already exists", code="order_exists") from None
    return order


def get_order(db: Session, order_id: int) -> Order:
    order = db.get(Order, order_id)
    if order is None:
        raise NotFoundError(f"Order {order_id} not found", code="order_not_found")
    return order


def get_order_by_external_id(db: Session, external_id: str) -> Order | None:
    return db.scalar(select(Order).where(Order.external_id == external_id))


def get_order_by_tracking_number(db: Session, tracking_number: str) -> Order | None:
    return db.scalar(select(Order).where(Order.tracking_number == tracking_number))


def list_orders(
    db: Session, *, status: OrderStatus | None = None, limit: int = 50, offset: int = 0
) -> tuple[list[Order], int]:
    query = select(Order)
    count_query = select(func.count()).select_from(Order)
    if status is not None:
        query = query.where(Order.status == status)
        count_query = count_query.where(Order.status == status)
    orders = list(db.scalars(query.order_by(Order.id.desc()).limit(limit).offset(offset)))
    return orders, db.scalar(count_query) or 0


def update_order(db: Session, order_id: int, data: schemas.OrderUpdate) -> Order:
    order = get_order(db, order_id)
    if order.status in (OrderStatus.SHIPPED, OrderStatus.DELIVERED, OrderStatus.CANCELLED, OrderStatus.FAILED):
        raise ConflictError(
            f"Order can no longer be edited (status: {order.status.value})", code="order_not_editable"
        )
    for field, value in data.model_dump(exclude_unset=True, exclude_none=True).items():
        setattr(order, field, value)
    db.commit()
    return order


def delete_order(db: Session, order_id: int) -> None:
    order = get_order(db, order_id)
    if order.status not in (OrderStatus.CANCELLED, OrderStatus.FAILED):
        raise ConflictError(
            "Only cancelled or failed orders can be deleted", code="order_not_deletable"
        )
    db.delete(order)
    db.commit()
