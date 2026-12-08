from fastapi import APIRouter, Depends
from fastapi.responses import JSONResponse
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.dependencies import Container, get_container, get_db

router = APIRouter(tags=["health"])


@router.get("/health", summary="Liveness + database check")
def health(db: Session = Depends(get_db), container: Container = Depends(get_container)):
    try:
        db.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse(status_code=503, content={"status": "degraded", "database": "unavailable"})
    return {
        "status": "ok",
        "database": "ok",
        "environment": container.settings.environment,
        "llm": "enabled" if container.messages.llm_enabled else "disabled (template fallback)",
    }
