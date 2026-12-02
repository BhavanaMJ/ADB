"""FastAPI application entrypoint for the ADB backend."""

import time
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.acquisition import router as acquisition_router
from app.api.artifacts import router as artifacts_router
from app.api.auth import router as auth_router
from app.api.health import router as health_router
from app.api.intelligence import router as intelligence_router
from app.api.llm import router as llm_router
from app.api.projects import router as projects_router
from app.api.reviews import router as reviews_router
from app.api.workflows import router as workflows_router
from app.core.config import Settings, get_settings
from app.core.logging import configure_logging, get_logger, request_id_var, sanitize_request_id
from app.core.metrics import record_http_request
from app.core.rate_limit import (
    RateLimitBackend,
    RateLimitBackendError,
    build_rate_limiter,
    classify_rate_limit_bucket,
    derive_client_key_hash,
)
from app.database.session import dispose_engine
from worker import WorkflowWorker, get_workflow_worker


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Validate config, initialize logging, start worker, and shut down cleanly."""
    settings = get_settings()
    settings.validate_runtime_configuration()
    configure_logging(level=settings.log_level, log_format=settings.log_format)
    logger = get_logger(__name__)
    logger.info("Starting %s v%s (%s)", settings.app_name, settings.app_version, settings.app_env)
    worker: WorkflowWorker = getattr(application.state, "worker", None) or get_workflow_worker()
    await worker.start()
    yield
    await worker.stop()
    dispose_engine()
    logger.info("Shutting down %s", settings.app_name)


def create_app(
    *,
    worker: WorkflowWorker | None = None,
    rate_limiter: RateLimitBackend | None = None,
    settings_override: Settings | None = None,
) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    settings = settings_override or get_settings()
    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="Autonomous Dataset Builder (ADB) backend service",
        lifespan=lifespan,
    )
    if worker is not None:
        application.state.worker = worker

    limiter = rate_limiter if rate_limiter is not None else build_rate_limiter(settings)
    application.state.rate_limiter = limiter
    req_logger = get_logger("adb.http")

    @application.middleware("http")
    async def observability_and_rate_limit_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        req_id = sanitize_request_id(request.headers.get("X-Request-ID"))
        token = request_id_var.set(req_id)
        started = time.perf_counter()
        status_code = 500
        try:
            active_limiter: RateLimitBackend | None = getattr(
                application.state, "rate_limiter", limiter
            )
            bucket_info = classify_rate_limit_bucket(request.url.path, settings)
            if active_limiter is not None and bucket_info is not None:
                bucket_name, limit = bucket_info
                client_hash = derive_client_key_hash(
                    client_host=request.client.host if request.client else None,
                    forwarded_for=request.headers.get("X-Forwarded-For"),
                    trusted_proxy_hosts=settings.trusted_proxy_hosts,
                )
                try:
                    decision = active_limiter.check_and_consume(
                        f"{bucket_name}:{client_hash}",
                        limit=limit,
                        window_seconds=settings.rate_limit_window_seconds,
                    )
                except RateLimitBackendError:
                    status_code = 503
                    resp_503 = JSONResponse(
                        status_code=503,
                        content={
                            "detail": "Rate-limit backend unavailable.",
                            "error_code": "rate_limit_backend_unavailable",
                        },
                        headers={"X-Request-ID": req_id, "Retry-After": "5"},
                    )
                    return resp_503

                if not decision.allowed:
                    status_code = 429
                    return JSONResponse(
                        status_code=429,
                        content={
                            "detail": "Rate limit exceeded. Try again later.",
                            "error_code": "rate_limit_exceeded",
                            "retry_after_seconds": decision.retry_after_seconds,
                        },
                        headers={
                            "X-Request-ID": req_id,
                            "Retry-After": str(decision.retry_after_seconds),
                            "X-RateLimit-Limit": str(decision.limit),
                            "X-RateLimit-Remaining": "0",
                        },
                    )

            response = await call_next(request)
            status_code = response.status_code
            response.headers["X-Request-ID"] = req_id
            return response
        finally:
            duration_s = time.perf_counter() - started
            route_obj = request.scope.get("route")
            route_path = getattr(route_obj, "path", None) or "unmatched"
            record_http_request(
                method=request.method,
                route=route_path,
                status_code=status_code,
                duration_seconds=duration_s,
            )
            req_logger.info(
                "http_request",
                extra={
                    "request_id": req_id,
                    "telemetry": {
                        "method": request.method,
                        "route": route_path,
                        "status_code": status_code,
                        "duration_ms": round(duration_s * 1000.0, 2),
                    },
                },
            )
            request_id_var.reset(token)

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    application.include_router(health_router)
    application.include_router(health_router, prefix="/api/v1")
    application.include_router(auth_router, prefix="/api/v1")
    application.include_router(projects_router, prefix="/api/v1")
    application.include_router(llm_router, prefix="/api/v1")
    application.include_router(workflows_router, prefix="/api/v1")
    application.include_router(artifacts_router, prefix="/api/v1")
    application.include_router(acquisition_router, prefix="/api/v1")
    application.include_router(reviews_router, prefix="/api/v1")
    application.include_router(intelligence_router, prefix="/api/v1")
    return application


app = create_app()
