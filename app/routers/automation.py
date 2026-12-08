from fastapi import APIRouter, Depends, Query

from app import schemas
from app.dependencies import Container, get_container
from app.services.automation import run_automation_cycle

router = APIRouter(prefix="/automation", tags=["automation"])


@router.post("/run", response_model=schemas.AutomationReport, summary="Run one automation cycle now")
def run_now(
    min_age_seconds: float | None = Query(
        default=None, ge=0, description="Only retry orders untouched for this long (default: STALE_ORDER_MINUTES). Use 0 for demos."
    ),
    container: Container = Depends(get_container),
):
    return run_automation_cycle(container.session_factory, container.gateway, container.settings, min_age_seconds=min_age_seconds)
