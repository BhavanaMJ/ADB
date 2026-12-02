"""Health, readiness, and Prometheus metrics API endpoints."""

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.schemas import SystemHealthResponse
from app.core.config import Settings, get_settings
from app.core.metrics import is_metrics_available, render_prometheus_metrics
from app.database.session import get_db
from app.storage import LocalStorage, S3Storage, build_storage_service

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    """Liveness health check response contract."""

    status: Literal["ok"] = Field(description="Service liveness status")
    service: str = Field(description="Application name")
    version: str = Field(description="Application semantic version")
    environment: str = Field(description="Active runtime environment")
    timestamp: datetime = Field(description="UTC timestamp of the health check")


class ReadinessResponse(BaseModel):
    """Readiness probe response contract."""

    status: Literal["ready", "not_ready"]
    database_ok: bool
    storage_ok: bool
    timestamp: datetime


def _check_dependencies(db: Session, settings: Settings) -> tuple[bool, bool]:
    """Check database and configured storage backend accessibility."""
    db_ok = False
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False

    storage_ok = False
    try:
        storage_svc = build_storage_service(settings)
        backend = getattr(storage_svc, "_backend", None)
        if isinstance(backend, LocalStorage):
            storage_root = settings.resolved_projects_dir
            storage_ok = storage_root.exists() and storage_root.is_dir()
        elif isinstance(backend, S3Storage):
            backend.check_connectivity()
            storage_ok = True
    except Exception:
        storage_ok = False

    return db_ok, storage_ok


@router.get("/health", response_model=HealthResponse, summary="Service liveness check")
def health_check() -> HealthResponse:
    """Fast process liveness check without external dependency I/O."""
    settings = get_settings()
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        timestamp=datetime.now(timezone.utc),
    )


@router.get(
    "/ready",
    response_model=ReadinessResponse,
    summary="Service readiness check",
)
def readiness_check(response: Response, db: Session = Depends(get_db)) -> ReadinessResponse:
    """Verify database and configured storage are ready; return 503 if degraded."""
    settings = get_settings()
    db_ok, storage_ok = _check_dependencies(db, settings)
    ready = db_ok and storage_ok
    if not ready:
        response.status_code = 503
    return ReadinessResponse(
        status="ready" if ready else "not_ready",
        database_ok=db_ok,
        storage_ok=storage_ok,
        timestamp=datetime.now(timezone.utc),
    )


@router.get(
    "/system/health",
    response_model=SystemHealthResponse,
    summary="System health check including database and storage",
)
def system_health_check(db: Session = Depends(get_db)) -> SystemHealthResponse:
    """Verify API, database connectivity, and configured storage accessibility."""
    settings = get_settings()
    db_ok, storage_ok = _check_dependencies(db, settings)
    overall: Literal["ok", "degraded"] = "ok" if (db_ok and storage_ok) else "degraded"
    return SystemHealthResponse(
        status=overall,
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        database_ok=db_ok,
        storage_ok=storage_ok,
        timestamp=datetime.now(timezone.utc),
    )


@router.get("/metrics", summary="Prometheus metrics exposition")
def metrics_endpoint() -> Response:
    """Expose low-cardinality Prometheus metrics when enabled and available."""
    settings = get_settings()
    if not settings.metrics_enabled:
        raise HTTPException(status_code=404, detail="Metrics endpoint is disabled.")
    if not is_metrics_available():
        raise HTTPException(
            status_code=501,
            detail=(
                "Prometheus metrics require optional 'prometheus-client' package. "
                "Install with: pip install 'adb-backend[observability]'."
            ),
        )
    payload, content_type = render_prometheus_metrics()
    return Response(content=payload, media_type=content_type)
