from fastapi import APIRouter, BackgroundTasks, Depends, Query
from sqlalchemy.orm import Session

from app import crud, schemas
from app.dependencies import Container, get_container, get_db
from app.models import OrderStatus
from app.services import order_workflow as workflow
from app.services.tasks import run_order_processing

router = APIRouter(prefix="/orders", tags=["orders"])


@router.post(
    "",
    response_model=schemas.OrderDetail,
    status_code=202,
    summary="Submit an order (processed asynchronously)",
    responses={409: {"model": schemas.ErrorResponse}, 422: {"model": schemas.ErrorResponse}},
)
def create_order(
    payload: schemas.OrderCreate,
    background_tasks: BackgroundTasks,
    db: Session = Depends(get_db),
    container: Container = Depends(get_container),
):
    """Validates and stores the order, answers **202 Accepted** immediately, and then
    reserves stock, charges the payment and creates the shipment in the background."""
    order = crud.create_order(db, payload)
    background_tasks.add_task(run_order_processing, container, order.id)
    return order


@router.get("", response_model=schemas.OrderPage)
def list_orders(
    status: OrderStatus | None = None,
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    db: Session = Depends(get_db),
):
    orders, total = crud.list_orders(db, status=status, limit=limit, offset=offset)
    return schemas.OrderPage(items=orders, total=total, limit=limit, offset=offset)  # type: ignore[arg-type]


@router.get("/{order_id}", response_model=schemas.OrderDetail)
def get_order(order_id: int, db: Session = Depends(get_db)):
    return crud.get_order(db, order_id)


@router.patch("/{order_id}", response_model=schemas.OrderDetail)
def update_order(order_id: int, payload: schemas.OrderUpdate, db: Session = Depends(get_db)):
    return crud.update_order(db, order_id, payload)


@router.post("/{order_id}/cancel", response_model=schemas.OrderDetail, summary="Cancel (and refund) an order")
def cancel_order(
    order_id: int,
    payload: schemas.CancelRequest | None = None,
    db: Session = Depends(get_db),
    container: Container = Depends(get_container),
):
    order = crud.get_order(db, order_id)
    reason = payload.reason if payload else "cancelled by operator"
    return workflow.cancel_order(db, container.gateway, order, reason)


@router.delete("/{order_id}", status_code=204, summary="Delete a cancelled or failed order")
def delete_order(order_id: int, db: Session = Depends(get_db)):
    crud.delete_order(db, order_id)


@router.get(
    "/{order_id}/customer-message",
    response_model=schemas.CustomerMessageOut,
    summary="Customer-friendly status update (LLM if configured, template otherwise)",
)
def customer_message(order_id: int, db: Session = Depends(get_db), container: Container = Depends(get_container)):
    return container.messages.customer_message(crud.get_order(db, order_id))
