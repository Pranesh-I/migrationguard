import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AsyncExitStack, asynccontextmanager
from time import monotonic
from uuid import uuid4

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import Response
from redis import Redis
from starlette.exceptions import HTTPException

from app.api.analyses import router as analyses_router
from app.api.auth import router as auth_router
from app.api.dependencies import router as dependencies_router
from app.api.errors import (
    api_error_response,
    error_response,
    error_responses,
    http_error,
    validation_error,
)
from app.api.github_bindings import router as github_bindings_router
from app.api.health import router
from app.api.internal_runner import router as internal_runner_router
from app.api.inventory import router as inventory_router
from app.api.jobs import router as jobs_router
from app.api.migrations import router as migrations_router
from app.api.orgs import router as orgs_router
from app.api.reports import router as reports_router
from app.api.snapshots import router as snapshots_router
from app.api.telemetry import router as telemetry_router
from app.api.telemetry_tokens import router as telemetry_tokens_router
from app.api.webhooks import router as github_webhook_router
from app.core.errors import ApiError
from app.core.operational_metrics import record
from app.core.request_context import request_id
from app.core.settings import Settings, postgres_url
from app.db.session import Database

logger = logging.getLogger("migrationguard")


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings if settings is not None else Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        async with AsyncExitStack() as resources:
            app.state.database = None
            app.state.broker = None
            if settings.database_url:
                database = Database(
                    postgres_url(settings.database_url), settings.dependency_timeout_seconds
                )
                resources.callback(database.close)
                app.state.database = database
            if settings.celery_broker_url:
                try:
                    broker = Redis.from_url(
                        settings.celery_broker_url.get_secret_value(),
                        socket_timeout=settings.dependency_timeout_seconds,
                        socket_connect_timeout=settings.dependency_timeout_seconds,
                    )
                except ValueError:
                    raise RuntimeError("Invalid broker connection settings") from None
                resources.callback(broker.close)
                app.state.broker = broker
            yield

    app = FastAPI(
        title="MigrationGuard",
        lifespan=lifespan,
        docs_url="/api/v1/docs",
        openapi_url="/api/v1/openapi.json",
        redoc_url=None,
        swagger_ui_oauth2_redirect_url=None,
        responses=error_responses(500),
    )
    app.state.settings = settings
    app.include_router(router, include_in_schema=False)
    app.include_router(router, prefix="/api/v1")
    app.include_router(auth_router, prefix="/api/v1")
    app.include_router(orgs_router, prefix="/api/v1")
    app.include_router(inventory_router, prefix="/api/v1")
    app.include_router(snapshots_router, prefix="/api/v1")
    app.include_router(migrations_router, prefix="/api/v1")
    app.include_router(telemetry_tokens_router, prefix="/api/v1")
    app.include_router(telemetry_router, prefix="/api/v1")
    app.include_router(dependencies_router, prefix="/api/v1")
    app.include_router(analyses_router, prefix="/api/v1")
    app.include_router(jobs_router, prefix="/api/v1")
    app.include_router(internal_runner_router, prefix="/api/v1")
    app.include_router(reports_router, prefix="/api/v1")
    app.include_router(github_bindings_router, prefix="/api/v1")
    app.include_router(github_webhook_router, prefix="/api/v1")
    app.add_exception_handler(ApiError, api_error_response)
    app.add_exception_handler(HTTPException, http_error)
    app.add_exception_handler(RequestValidationError, validation_error)

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        correlation_id = uuid4()
        reset = request_id.set(correlation_id)
        request.state.request_id = correlation_id.hex
        started = monotonic()
        try:
            response = await call_next(request)
        except Exception as error:
            logger.error(
                "request_failed request_id=%s error_type=%s",
                request.state.request_id,
                type(error).__name__,
            )
            response = error_response(request, 500, "internal_error", "Internal server error")
        finally:
            request_id.reset(reset)
        response.headers["X-Request-ID"] = request.state.request_id
        record(
            request.url.path, response.status_code, monotonic() - started, request.state.request_id
        )
        return response

    return app
