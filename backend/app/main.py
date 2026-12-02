"""FastAPI application entrypoint for the ADB backend."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api.artifacts import router as artifacts_router
from app.api.health import router as health_router
from app.api.llm import router as llm_router
from app.api.projects import router as projects_router
from app.api.workflows import router as workflows_router
from app.core.config import get_settings
from app.core.logging import configure_logging, get_logger
from worker import WorkflowWorker, get_workflow_worker


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    """Initialize logging, start background worker, and shut down cleanly."""
    settings = get_settings()
    configure_logging(level=settings.log_level, log_format=settings.log_format)
    logger = get_logger(__name__)
    logger.info("Starting %s v%s (%s)", settings.app_name, settings.app_version, settings.app_env)
    worker: WorkflowWorker = getattr(application.state, "worker", None) or get_workflow_worker()
    await worker.start()
    yield
    await worker.stop()
    logger.info("Shutting down %s", settings.app_name)


def create_app(*, worker: WorkflowWorker | None = None) -> FastAPI:
    """Create and configure the FastAPI application instance."""
    settings = get_settings()
    application = FastAPI(
        title=settings.app_name,
        version=settings.app_version,
        description="Autonomous Dataset Builder (ADB) backend service",
        lifespan=lifespan,
    )
    if worker is not None:
        application.state.worker = worker

    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    application.include_router(health_router)
    application.include_router(health_router, prefix="/api/v1")
    application.include_router(projects_router, prefix="/api/v1")
    application.include_router(llm_router, prefix="/api/v1")
    application.include_router(workflows_router, prefix="/api/v1")
    application.include_router(artifacts_router, prefix="/api/v1")
    return application


app = create_app()
