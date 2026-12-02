"""REST API endpoints for dataset artifacts, quality/benchmark/export reports, and review."""

import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.orm import Session

from app.auth.dependencies import (
    ALL_PROJECT_ROLES,
    REVIEW_OR_CONTRIBUTE_ROLES,
    REVIEW_ROLES,
    require_project_role,
)
from app.database.models import ArtifactType, WorkflowStatus
from app.database.models.auth import User
from app.database.repositories import WorkflowRepository
from app.database.session import get_db
from app.exporting import (
    ImportedReviewEnvelope,
    ReviewAcceptanceRecord,
    ReviewAcceptanceRequest,
    ReviewPackageError,
)
from app.services.artifact_service import (
    ArtifactIntegrityError,
    ArtifactNotFoundError,
    ArtifactSecurityError,
    ArtifactService,
)
from app.storage import StorageService, get_storage_service

router = APIRouter(tags=["artifacts"])


class DatasetArtifactResponse(BaseModel):
    """Serialized DatasetArtifact metadata (never exposes raw absolute paths)."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    workflow_run_id: uuid.UUID
    artifact_type: ArtifactType
    artifact_format: str
    relative_path: str
    filename: str
    mime_type: str
    file_size: int
    sha256_checksum: str
    record_count: int | None
    summary_metadata: dict[str, Any]
    version: int
    created_at: datetime
    updated_at: datetime


class WorkflowQualityResponse(BaseModel):
    """Validation and deduplication report payload for a workflow run."""

    workflow_run_id: str
    project_id: str
    status: str
    validation_report: dict[str, Any] | None = None
    deduplication_report: dict[str, Any] | None = None


class WorkflowBenchmarkResponse(BaseModel):
    """Benchmark and dataset profile payload for a workflow run."""

    workflow_run_id: str
    project_id: str
    status: str
    benchmark_report: dict[str, Any] | None = None
    dataset_profile: dict[str, Any] | None = None


class WorkflowExportsResponse(BaseModel):
    """Export manifest, review status, and artifact list for a workflow run."""

    workflow_run_id: str
    project_id: str
    status: str
    export_version: int = 1
    available_export_versions: list[int] = Field(default_factory=list)
    export_manifest: dict[str, Any] | None = None
    review_package_exists: bool
    review_package_path: str | None = None
    review_package_checksum: str | None = None
    review_state: str
    latest_review_result: dict[str, Any] | None = None
    latest_acceptance: dict[str, Any] | None = None
    review_history: list[dict[str, Any]] = Field(default_factory=list)
    artifacts: list[DatasetArtifactResponse] = Field(default_factory=list)


def get_artifact_service(
    db: Session = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> ArtifactService:
    """FastAPI dependency constructing ArtifactService."""
    return ArtifactService(db=db, storage=storage)


@router.get(
    "/projects/{project_id}/artifacts",
    response_model=list[DatasetArtifactResponse],
    summary="List all tracked artifacts for a project",
)
def list_project_artifacts(
    project_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: ArtifactService = Depends(get_artifact_service),
) -> list[DatasetArtifactResponse]:
    """Return all DatasetArtifact records belonging to a project."""
    try:
        items = service.list_project_artifacts(project_id)
    except ArtifactNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return [DatasetArtifactResponse.model_validate(item) for item in items]


@router.get(
    "/artifacts/{artifact_id}",
    response_model=DatasetArtifactResponse,
    summary="Get metadata for a single artifact",
)
def get_artifact(
    artifact_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: ArtifactService = Depends(get_artifact_service),
) -> DatasetArtifactResponse:
    """Retrieve metadata for a single DatasetArtifact."""
    try:
        item = service.get_artifact(artifact_id)
    except ArtifactNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return DatasetArtifactResponse.model_validate(item)


@router.get(
    "/artifacts/{artifact_id}/download",
    summary="Safely download a project artifact file with SHA-256 verification",
)
def download_artifact(
    artifact_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: ArtifactService = Depends(get_artifact_service),
) -> Response:
    """Download an artifact safely after verifying SHA-256 against the stored checksum."""
    try:
        artifact, data = service.get_downloadable_artifact(artifact_id)
    except ArtifactNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ArtifactSecurityError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except ArtifactIntegrityError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    return Response(
        content=data,
        media_type=artifact.mime_type,
        headers={
            "Content-Disposition": f'attachment; filename="{artifact.filename}"',
            "X-Artifact-SHA256": artifact.sha256_checksum,
        },
    )


@router.get(
    "/workflows/{workflow_run_id}/quality",
    response_model=WorkflowQualityResponse,
    summary="Get validation and deduplication reports for a workflow run",
)
def get_workflow_quality(
    workflow_run_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: ArtifactService = Depends(get_artifact_service),
) -> WorkflowQualityResponse:
    """Return workflow-scoped validation and deduplication reports."""
    try:
        payload = service.get_workflow_quality(workflow_run_id)
    except ArtifactNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return WorkflowQualityResponse.model_validate(payload)


@router.get(
    "/workflows/{workflow_run_id}/benchmark",
    response_model=WorkflowBenchmarkResponse,
    summary="Get benchmark and dataset profile reports for a workflow run",
)
def get_workflow_benchmark(
    workflow_run_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: ArtifactService = Depends(get_artifact_service),
) -> WorkflowBenchmarkResponse:
    """Return workflow-scoped benchmark and dataset profile reports."""
    try:
        payload = service.get_workflow_benchmark(workflow_run_id)
    except ArtifactNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return WorkflowBenchmarkResponse.model_validate(payload)


@router.get(
    "/workflows/{workflow_run_id}/exports",
    response_model=WorkflowExportsResponse,
    summary="Get export manifest, review status, and artifacts for a workflow run",
)
def get_workflow_exports(
    workflow_run_id: uuid.UUID,
    export_version: int | None = None,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: ArtifactService = Depends(get_artifact_service),
) -> WorkflowExportsResponse:
    """Return workflow-scoped export manifest, review status, and artifacts."""
    try:
        payload = service.get_workflow_exports(
            workflow_run_id, export_version=export_version
        )
    except ArtifactNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return WorkflowExportsResponse.model_validate(payload)


@router.post(
    "/workflows/{workflow_run_id}/review-result",
    response_model=ImportedReviewEnvelope,
    summary="Import an external ChatGPT QA review result (unverified until accepted)",
)
def import_workflow_review_result(
    workflow_run_id: uuid.UUID,
    payload: dict[str, Any],
    _actor: User = Depends(require_project_role(REVIEW_OR_CONTRIBUTE_ROLES)),
    db: Session = Depends(get_db),
    service: ArtifactService = Depends(get_artifact_service),
) -> ImportedReviewEnvelope:
    """Validate package checksum and import an external review result as unverified."""
    run = WorkflowRepository(db).get_by_id(workflow_run_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow {workflow_run_id} not found",
        )
    if run.status not in (
        WorkflowStatus.COMPLETED,
        WorkflowStatus.COMPLETED_WITH_WARNINGS,
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot import review result while workflow status is {run.status.value!r}."
            ),
        )

    try:
        return service.import_review_result(workflow_run_id, payload)
    except ArtifactNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ReviewPackageError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc


@router.post(
    "/workflows/{workflow_run_id}/review-accept",
    response_model=ReviewAcceptanceRecord,
    summary="Explicitly accept a previously imported review result as an operator",
)
def accept_workflow_review_result(
    workflow_run_id: uuid.UUID,
    payload: ReviewAcceptanceRequest,
    actor: User = Depends(require_project_role(REVIEW_ROLES)),
    db: Session = Depends(get_db),
    service: ArtifactService = Depends(get_artifact_service),
) -> ReviewAcceptanceRecord:
    """Record explicit operator acceptance of an imported ChatGPT review result."""
    payload = payload.model_copy(update={"operator_id": actor.username})
    run = WorkflowRepository(db).get_by_id(workflow_run_id)
    if run is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Workflow {workflow_run_id} not found",
        )
    if run.status not in (
        WorkflowStatus.COMPLETED,
        WorkflowStatus.COMPLETED_WITH_WARNINGS,
    ):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=(
                f"Cannot accept review result while workflow status is {run.status.value!r}."
            ),
        )

    try:
        return service.accept_review_result(workflow_run_id, payload)
    except ArtifactNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ReviewPackageError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)
        ) from exc
