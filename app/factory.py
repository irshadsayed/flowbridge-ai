"""Application factory: builds a fully wired FastAPI app.

Tests call `create_app()` with their own settings / fake partner transport;
`app/main.py` calls it with the real environment settings.
"""

import asyncio
import logging
import time
import uuid
from contextlib import asynccontextmanager

import httpx
from fastapi import FastAPI, Request

from app.config import Settings, get_settings
from app.database import Base, build_engine, build_session_factory
from app.dependencies import Container
from app.errors import register_error_handlers
from app.integrations.client import ExternalApiClient
from app.integrations.mock_services import MockPartnerService
from app.integrations.mock_services import router as mock_router
from app.logging_config import request_id_var, setup_logging
from app.routers import automation, health, orders, products, webhooks
from app.services.automation import run_automation_cycle
from app.services.llm import MessageGenerator

logger = logging.getLogger(__name__)


async def _automation_loop(container: Container) -> None:
    interval = container.settings.automation_interval_seconds
    logger.info("automation_scheduler_started", extra={"interval_seconds": interval})
    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.to_thread(run_automation_cycle, container.session_factory, container.gateway, container.settings)
        except Exception:
            logger.exception("automation_cycle_crashed")


def create_app(
    settings: Settings | None = None,
    *,
    transport: httpx.BaseTransport | None = None,
    mock_partner: MockPartnerService | None = None,
    llm_transport: httpx.BaseTransport | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    setup_logging(settings.log_level, settings.log_format)

    engine = build_engine(settings.database_url)
    Base.metadata.create_all(engine)  # simple for a demo; use Alembic migrations in a real project

    container = Container(
        settings=settings,
        engine=engine,
        session_factory=build_session_factory(engine),
        gateway=ExternalApiClient(
            settings.external_api_base_url,
            timeout=settings.external_api_timeout_seconds,
            max_attempts=settings.external_api_max_attempts,
            backoff_seconds=settings.external_api_backoff_seconds,
            transport=transport,
        ),
        mock_partner=mock_partner or MockPartnerService(),
        messages=MessageGenerator(settings, transport=llm_transport),
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        task = asyncio.create_task(_automation_loop(container)) if settings.automation_enabled else None
        logger.info("app_started", extra={"environment": settings.environment})
        yield
        if task:
            task.cancel()
        container.gateway.close()
        engine.dispose()
        logger.info("app_stopped")

    app = FastAPI(
        title=settings.app_name,
        version="1.0.0",
        description="Integration & automation demo: e-commerce order workflow, partner REST APIs, webhooks and background jobs.",
        lifespan=lifespan,
    )
    app.state.container = container
    register_error_handlers(app)

    @app.middleware("http")
    async def request_context(request: Request, call_next):
        request_id = request.headers.get("X-Request-ID") or uuid.uuid4().hex
        request.state.request_id = request_id
        request_id_var.set(request_id)
        started = time.perf_counter()
        try:
            response = await call_next(request)
        except Exception:
            logger.exception("request_failed", extra={"method": request.method, "path": request.url.path})
            raise
        response.headers["X-Request-ID"] = request_id
        logger.info(
            "request_completed",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status": response.status_code,
                "duration_ms": round((time.perf_counter() - started) * 1000, 1),
            },
        )
        return response

    for router in (health.router, products.router, orders.router, webhooks.router, automation.router, mock_router):
        app.include_router(router)
    return app
