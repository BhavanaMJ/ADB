"""REST API endpoints for data acquisition, local import, and provenance tracking."""

import base64
import binascii
import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.acquisition.exceptions import (
    AcquisitionError,
    AcquisitionLimitError,
    LocalImportError,
    ProviderError,
    ProviderRateLimitError,
    ProviderUnavailableError,
)
from app.acquisition.models import (
    LocalImportReport,
    ProvenanceRecord,
    ProviderDescriptor,
    SourceSearchRequest,
    SourceSearchResult,
)
from app.acquisition.service import AcquisitionService
from app.auth.dependencies import (
    ALL_PROJECT_ROLES,
    CONTRIBUTE_ROLES,
    get_current_user,
    require_project_role,
)
from app.core.config import Settings, get_settings
from app.database.models.acquisition import AcquiredSourceItem, AcquisitionRun
from app.database.models.auth import User
from app.database.repositories.acquisition_repository import AcquisitionRepository
from app.database.repositories.project_repository import ProjectRepository
from app.database.session import get_db
from app.storage import StorageService, get_storage_service

router = APIRouter(tags=["acquisition"])


class AcquireRunRequest(BaseModel):
    """Request to acquire explicitly selected source items from a persisted search."""

    model_config = ConfigDict(extra="forbid")

    provider: str = Field(min_length=1)
    search_id: str = Field(min_length=1)
    selected_provider_item_ids: list[str] = Field(min_length=1)
    allowed_media_types: list[str] | None = None


class LocalImportRequest(BaseModel):
    """JSON payload for importing a local CSV, JSON, JSONL, or Parquet file."""

    filename: str = Field(min_length=1, max_length=255)
    content_base64: str = Field(min_length=1)
    confirm_overwrite: bool = False


class AcquiredSourceItemResponse(BaseModel):
    """Serialized acquired or attempted source item."""

    id: uuid.UUID
    project_id: uuid.UUID
    acquisition_run_id: uuid.UUID
    provider: str
    provider_item_id: str
    title: str
    creator: str | None = None
    source_page_url: str | None = None
    original_media_url: str | None = None
    media_type: str
    mime_type: str | None = None
    acquisition_status: str
    license_evidence_status: str
    rights_review_required: bool
    commercial_ready: bool
    release_ready: bool
    relative_storage_path: str | None = None
    provenance_path: str | None = None
    file_checksum: str | None = None
    file_size_bytes: int
    error_message: str | None = None
    created_at: datetime


class AcquisitionRunResponse(BaseModel):
    """Serialized acquisition run summary."""

    id: uuid.UUID
    project_id: uuid.UUID
    provider: str
    search_query: str
    status: str
    selected_count: int
    acquired_count: int
    failed_count: int
    rejected_count: int
    manifest_path: str | None = None
    manifest_sha256: str | None = None
    started_at: datetime
    completed_at: datetime | None = None
    error_summary: list[str] = Field(default_factory=list)


class AcquisitionRunDetailResponse(AcquisitionRunResponse):
    """Detailed acquisition run including per-item records."""

    items: list[AcquiredSourceItemResponse] = Field(default_factory=list)


def _to_item_response(item: AcquiredSourceItem) -> AcquiredSourceItemResponse:
    return AcquiredSourceItemResponse(
        id=item.id,
        project_id=item.project_id,
        acquisition_run_id=item.acquisition_run_id,
        provider=item.provider,
        provider_item_id=item.provider_item_id,
        title=item.title,
        creator=item.creator,
        source_page_url=item.source_page_url,
        original_media_url=item.original_media_url,
        media_type=item.media_type,
        mime_type=item.mime_type,
        acquisition_status=item.acquisition_status,
        license_evidence_status=item.license_evidence_status,
        rights_review_required=item.rights_review_required,
        commercial_ready=False,
        release_ready=False,
        relative_storage_path=item.relative_storage_path,
        provenance_path=item.provenance_path,
        file_checksum=item.file_checksum,
        file_size_bytes=item.file_size_bytes,
        error_message=item.error_message,
        created_at=item.created_at,
    )


def _to_run_response(run: AcquisitionRun) -> AcquisitionRunResponse:
    return AcquisitionRunResponse(
        id=run.id,
        project_id=run.project_id,
        provider=run.provider,
        search_query=run.search_query,
        status=run.status,
        selected_count=run.selected_count,
        acquired_count=run.acquired_count,
        failed_count=run.failed_count,
        rejected_count=run.rejected_count,
        manifest_path=run.manifest_path,
        manifest_sha256=run.manifest_sha256,
        started_at=run.started_at,
        completed_at=run.completed_at,
        error_summary=list(run.error_summary or []),
    )


def get_acquisition_service(
    db: Session = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> AcquisitionService:
    """Build AcquisitionService dependency."""
    return AcquisitionService(db=db, storage=storage)


def _require_project_exists(db: Session, project_id: uuid.UUID) -> None:
    if ProjectRepository(db).get_by_id(project_id) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Project {project_id} not found.",
        )


@router.get(
    "/acquisition/providers",
    response_model=list[ProviderDescriptor],
    summary="List registered source discovery providers",
)
def list_acquisition_providers(
    _actor: User = Depends(get_current_user),
    service: AcquisitionService = Depends(get_acquisition_service),
) -> list[ProviderDescriptor]:
    """Return all registered source discovery providers and capabilities."""
    return list(service.list_providers())


@router.post(
    "/projects/{project_id}/acquisition/search",
    response_model=SourceSearchResult,
    summary="Search a source discovery provider without downloading media",
)
def search_sources(
    project_id: uuid.UUID,
    payload: SourceSearchRequest,
    _actor: User = Depends(require_project_role(CONTRIBUTE_ROLES)),
    db: Session = Depends(get_db),
    service: AcquisitionService = Depends(get_acquisition_service),
) -> SourceSearchResult:
    """Execute a bounded metadata search and persist preview session."""
    _require_project_exists(db, project_id)
    try:
        return service.search_sources(project_id=project_id, request=payload)
    except AcquisitionLimitError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ProviderRateLimitError as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)
        ) from exc
    except ProviderUnavailableError as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc
    except (ProviderError, AcquisitionError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get(
    "/projects/{project_id}/acquisition/search/{search_id}",
    response_model=SourceSearchResult,
    summary="Retrieve a persisted discovery search session",
)
def get_search_session(
    project_id: uuid.UUID,
    search_id: str,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    db: Session = Depends(get_db),
    service: AcquisitionService = Depends(get_acquisition_service),
) -> SourceSearchResult:
    """Return previously searched discovery results for preview/selection."""
    _require_project_exists(db, project_id)
    try:
        return service.get_search_session(project_id=project_id, search_id=search_id)
    except AcquisitionError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/projects/{project_id}/acquisition/runs",
    response_model=AcquisitionRunDetailResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Acquire explicitly selected source items",
)
def create_acquisition_run(
    project_id: uuid.UUID,
    payload: AcquireRunRequest,
    _actor: User = Depends(require_project_role(CONTRIBUTE_ROLES)),
    db: Session = Depends(get_db),
    service: AcquisitionService = Depends(get_acquisition_service),
) -> AcquisitionRunDetailResponse:
    """Download, verify, and persist provenance for explicitly selected items."""
    _require_project_exists(db, project_id)
    try:
        run = service.acquire_selected(
            project_id=project_id,
            provider_id=payload.provider,
            search_id=payload.search_id,
            selected_provider_item_ids=payload.selected_provider_item_ids,
            allowed_media_types=(
                set(payload.allowed_media_types) if payload.allowed_media_types else None
            ),
        )
    except AcquisitionLimitError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (ProviderError, AcquisitionError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    base = _to_run_response(run)
    return AcquisitionRunDetailResponse(
        **base.model_dump(),
        items=[_to_item_response(i) for i in run.items],
    )


@router.get(
    "/projects/{project_id}/acquisition/runs",
    response_model=list[AcquisitionRunResponse],
    summary="List acquisition runs for a project",
)
def list_acquisition_runs(
    project_id: uuid.UUID,
    limit: int = Query(default=25, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    db: Session = Depends(get_db),
) -> list[AcquisitionRunResponse]:
    """List persisted acquisition runs for a project."""
    _require_project_exists(db, project_id)
    runs = AcquisitionRepository(db).list_runs_for_project(
        project_id, limit=limit, offset=offset
    )
    return [_to_run_response(r) for r in runs]


@router.get(
    "/projects/{project_id}/acquisition/runs/{run_id}",
    response_model=AcquisitionRunDetailResponse,
    summary="Get details for an acquisition run",
)
def get_acquisition_run(
    project_id: uuid.UUID,
    run_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    db: Session = Depends(get_db),
) -> AcquisitionRunDetailResponse:
    """Return a single acquisition run and its item records."""
    _require_project_exists(db, project_id)
    run = AcquisitionRepository(db).get_run(run_id)
    if run is None or run.project_id != project_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Acquisition run {run_id} not found.",
        )
    base = _to_run_response(run)
    return AcquisitionRunDetailResponse(
        **base.model_dump(),
        items=[_to_item_response(i) for i in run.items],
    )


@router.get(
    "/projects/{project_id}/acquisition/items",
    response_model=list[AcquiredSourceItemResponse],
    summary="List acquired source items for a project",
)
def list_acquired_items(
    project_id: uuid.UUID,
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    db: Session = Depends(get_db),
) -> list[AcquiredSourceItemResponse]:
    """List persisted acquired source items for a project."""
    _require_project_exists(db, project_id)
    items = AcquisitionRepository(db).list_items_for_project(
        project_id, status=status_filter, limit=limit, offset=offset
    )
    return [_to_item_response(i) for i in items]


@router.get(
    "/projects/{project_id}/acquisition/items/{item_id}",
    response_model=AcquiredSourceItemResponse,
    summary="Get a single acquired source item",
)
def get_acquired_item(
    project_id: uuid.UUID,
    item_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    db: Session = Depends(get_db),
) -> AcquiredSourceItemResponse:
    """Return details for a single acquired source item."""
    _require_project_exists(db, project_id)
    item = AcquisitionRepository(db).get_item(item_id)
    if item is None or item.project_id != project_id:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Acquired source item {item_id} not found.",
        )
    return _to_item_response(item)


@router.get(
    "/projects/{project_id}/acquisition/items/{item_id}/provenance",
    response_model=ProvenanceRecord,
    summary="Get immutable provenance record for an acquired item",
)
def get_acquired_item_provenance(
    project_id: uuid.UUID,
    item_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    db: Session = Depends(get_db),
) -> Any:
    """Return immutable provenance metadata for an acquired source item."""
    _require_project_exists(db, project_id)
    item = AcquisitionRepository(db).get_item(item_id)
    if item is None or item.project_id != project_id or not item.provenance_metadata:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Provenance record for item {item_id} not found.",
        )
    return ProvenanceRecord.model_validate(item.provenance_metadata)


@router.post(
    "/projects/{project_id}/acquisition/import",
    response_model=LocalImportReport,
    status_code=status.HTTP_201_CREATED,
    summary="Import a local CSV, JSON, JSONL, or Parquet dataset",
)
def import_local_dataset(
    project_id: uuid.UUID,
    payload: LocalImportRequest,
    _actor: User = Depends(require_project_role(CONTRIBUTE_ROLES)),
    db: Session = Depends(get_db),
    service: AcquisitionService = Depends(get_acquisition_service),
    settings: Settings = Depends(get_settings),
) -> LocalImportReport:
    """Validate, import, and record provenance for a local tabular dataset."""
    _require_project_exists(db, project_id)
    max_bytes = settings.acquisition_import_max_bytes
    max_b64_len = ((max_bytes + 2) // 3) * 4 + 16
    if len(payload.content_base64) > max_b64_len:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Encoded import payload exceeds maximum allowed size ({max_bytes} bytes).",
        )
    try:
        raw_bytes = base64.b64decode(payload.content_base64, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid base64 file content.",
        ) from exc

    try:
        return service.import_local_dataset(
            project_id=project_id,
            filename=payload.filename,
            raw_bytes=raw_bytes,
            confirm_overwrite=payload.confirm_overwrite,
        )
    except LocalImportError as exc:
        detail = str(exc)
        code = (
            status.HTTP_409_CONFLICT
            if "already exists" in detail
            else status.HTTP_400_BAD_REQUEST
        )
        raise HTTPException(status_code=code, detail=detail) from exc
    except AcquisitionError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

