"""Application factory.

``create_app()`` builds a fully wired FastAPI app. Uvicorn runs it with
``--factory``; tests call it with a prepared :class:`AppContext`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import APIRouter, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.routing import APIRoute
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from starlette.middleware.trustedhost import TrustedHostMiddleware

from agentic_api.errors import install_error_handlers
from agentic_api.middleware import (
    BodySizeLimitMiddleware,
    RequestContextMiddleware,
    SecurityHeadersMiddleware,
    UnhandledErrorMiddleware,
)
from agentic_api.openapi import install_openapi
from agentic_api.routers import admin, auth, conversations, health, knowledge
from agentic_core.logging import configure_logging, get_logger
from agentic_core.settings import Settings, get_settings
from agentic_core.telemetry import setup_telemetry, shutdown_telemetry
from agentic_services.context import AppContext, create_context

log = get_logger(__name__)

API_PREFIX = "/api/v1"
API_VERSION = "1.0.0"


def _operation_id(route: APIRoute) -> str:
    # Function names become operation ids, which become the generated client's
    # method names (list_threads -> listThreads).
    return route.name


def create_app(settings: Settings | None = None, context: AppContext | None = None) -> FastAPI:
    settings = settings or (context.settings if context else get_settings())
    configure_logging(settings, service="api")

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        owns_context = context is None
        ctx = context or await create_context(settings)
        app.state.ctx = ctx
        log.info("api_started", environment=settings.environment, auth_mode=settings.auth_mode)
        try:
            yield
        finally:
            if owns_context:
                await ctx.aclose()
                shutdown_telemetry()
            log.info("api_stopped")

    docs_enabled = not settings.is_production
    app = FastAPI(
        title=f"{settings.app_name} API",
        version=API_VERSION,
        description="Agentic application platform API.",
        lifespan=lifespan,
        generate_unique_id_function=_operation_id,
        openapi_url="/api/openapi.json" if docs_enabled else None,
        docs_url="/api/docs" if docs_enabled else None,
        redoc_url=None,
        debug=False,  # never render stack traces; errors go through the handlers
    )

    v1 = APIRouter(prefix=API_PREFIX)
    v1.include_router(auth.router)
    v1.include_router(conversations.router)
    v1.include_router(knowledge.router)
    v1.include_router(admin.router)
    app.include_router(health.router)
    app.include_router(v1)

    install_error_handlers(app)
    install_openapi(app)

    # Middleware runs outermost first, in reverse order of registration.
    app.add_middleware(UnhandledErrorMiddleware)
    app.add_middleware(SecurityHeadersMiddleware, settings=settings)
    app.add_middleware(
        BodySizeLimitMiddleware,
        default_limit=settings.max_request_body_bytes,
        upload_limit=settings.max_upload_bytes,
    )
    if settings.cors_allowed_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_allowed_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PATCH", "DELETE"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "Idempotency-Key",
                "Last-Event-ID",
                "X-API-Key",
                "X-CSRF-Token",
                "X-Request-ID",
            ],
            expose_headers=["X-Request-ID", "Retry-After", "Idempotent-Replayed"],
            max_age=600,
        )
    if settings.trusted_hosts != ["*"]:
        app.add_middleware(TrustedHostMiddleware, allowed_hosts=settings.trusted_hosts)
    app.add_middleware(RequestContextMiddleware)

    if context is None:
        setup_telemetry(settings, service="api")
    FastAPIInstrumentor.instrument_app(app, excluded_urls="healthz,readyz")
    return app
