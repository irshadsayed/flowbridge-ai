"""Error handling: every failure is returned in the same JSON shape.

    {"error": {"code": "...", "message": "...", "details": ..., "request_id": "..."}}
"""

import logging

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.orm.exc import StaleDataError
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.exceptions import AppError

logger = logging.getLogger(__name__)


def format_validation_errors(errors: list[dict]) -> list[dict]:
    return [
        {"field": ".".join(str(part) for part in e.get("loc", []) if part != "body"), "message": e.get("msg", ""), "type": e.get("type", "")}
        for e in errors
    ]


def _body(request: Request, code: str, message: str, details=None) -> dict:
    return {"error": {"code": code, "message": message, "details": details, "request_id": getattr(request.state, "request_id", None)}}


def register_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError):
        level = logging.ERROR if exc.status_code >= 500 else logging.INFO
        logger.log(level, "app_error", extra={"code": exc.code, "status": exc.status_code, "error_message": exc.message})
        return JSONResponse(status_code=exc.status_code, content=_body(request, exc.code, exc.message, exc.details))

    @app.exception_handler(StaleDataError)
    async def stale_handler(request: Request, exc: StaleDataError):
        return JSONResponse(
            status_code=409,
            content=_body(request, "concurrent_update", "The order was modified by another process; please retry"),
        )

    @app.exception_handler(RequestValidationError)
    async def validation_handler(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content=_body(request, "validation_error", "Request validation failed", format_validation_errors(exc.errors())),
        )

    @app.exception_handler(StarletteHTTPException)
    async def http_handler(request: Request, exc: StarletteHTTPException):
        code = {404: "not_found", 405: "method_not_allowed"}.get(exc.status_code, "http_error")
        return JSONResponse(status_code=exc.status_code, content=_body(request, code, str(exc.detail)))

    @app.exception_handler(Exception)
    async def unhandled_handler(request: Request, exc: Exception):
        logger.exception("unhandled_exception", extra={"path": request.url.path})
        # Never leak internals to the client.
        return JSONResponse(status_code=500, content=_body(request, "internal_error", "Internal server error"))
