"""Health check API endpoints and Pydantic response schemas."""

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.api.schemas import SystemHealthResponse
from app.core.config import get_settings
from app.database.session import get_db

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    """Health check response contract."""

    status: Literal["ok"] = Field(description="Service health status")
    service: str = Field(description="Application name")
    version: str = Field(description="Application semantic version")
    environment: str = Field(description="Active runtime environment")
    timestamp: datetime = Field(description="UTC timestamp of the health check")


@router.get("/health", response_model=HealthResponse, summary="Service health check")
def health_check() -> HealthResponse:
    """Return current service health status."""
    settings = get_settings()
    return HealthResponse(
        status="ok",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        timestamp=datetime.now(timezone.utc),
    )


@router.get(
    "/system/health",
    response_model=SystemHealthResponse,
    summary="System health check including database and storage",
)
def system_health_check(db: Session = Depends(get_db)) -> SystemHealthResponse:
    """Verify API, database connectivity, and storage root accessibility."""
    settings = get_settings()
    db_ok = False
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False

    storage_root = settings.resolved_projects_dir
    storage_ok = storage_root.exists() and storage_root.is_dir()

    overall = "ok" if (db_ok and storage_ok) else "degraded"
    return SystemHealthResponse(
        status=overall,
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        database_ok=db_ok,
        storage_ok=storage_ok,
        timestamp=datetime.now(timezone.utc),
    )
