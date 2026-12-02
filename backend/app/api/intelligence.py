"""FastAPI routes for Phase 8 Dataset Intelligence & targeted regeneration."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.auth.dependencies import (
    ALL_PROJECT_ROLES,
    CONTRIBUTE_ROLES,
    require_project_role,
)
from app.core.config import Settings, get_settings
from app.database.models.auth import User
from app.database.session import get_db
from app.intelligence.exceptions import (
    IntelligenceError,
    IntelligenceExecutionError,
    IntelligenceNotFoundError,
    UnsupportedModalityError,
)
from app.intelligence.models import (
    AnalyzeIntelligenceRequest,
    DatasetIntelligenceReport,
    RegenerationOutcome,
    SpecDiagnosticReport,
    SpecDiagnosticsRequest,
    TargetedRegenerationRequest,
)
from app.intelligence.service import DatasetIntelligenceService
from app.llm import ModelRouter, get_model_router
from app.storage import StorageService, get_storage_service

router = APIRouter(tags=["intelligence"])


def get_intelligence_service(
    db: Session = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
    settings: Settings = Depends(get_settings),
    model_router: ModelRouter = Depends(get_model_router),
) -> DatasetIntelligenceService:
    """FastAPI dependency constructing DatasetIntelligenceService."""
    return DatasetIntelligenceService(
        db=db,
        storage=storage,
        settings=settings,
        model_router=model_router,
    )


def _handle_intelligence_error(exc: IntelligenceError) -> HTTPException:
    if isinstance(exc, IntelligenceNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, UnsupportedModalityError):
        return HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc))
    if isinstance(exc, IntelligenceExecutionError):
        return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post(
    "/projects/{project_id}/intelligence/spec-diagnostics",
    response_model=SpecDiagnosticReport,
    summary="Run pre-generation specification intelligence diagnostics",
)
def run_spec_diagnostics(
    project_id: uuid.UUID,
    payload: SpecDiagnosticsRequest,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: DatasetIntelligenceService = Depends(get_intelligence_service),
) -> SpecDiagnosticReport:
    try:
        return service.run_spec_diagnostics(
            project_id=project_id, specification_id=payload.specification_id
        )
    except IntelligenceError as exc:
        raise _handle_intelligence_error(exc) from exc


@router.post(
    "/projects/{project_id}/intelligence/analyze",
    response_model=DatasetIntelligenceReport,
    status_code=status.HTTP_201_CREATED,
    summary="Analyze text or tabular dataset records and persist a versioned intelligence report",
)
def analyze_dataset_intelligence(
    project_id: uuid.UUID,
    payload: AnalyzeIntelligenceRequest,
    _actor: User = Depends(require_project_role(CONTRIBUTE_ROLES)),
    service: DatasetIntelligenceService = Depends(get_intelligence_service),
) -> DatasetIntelligenceReport:
    try:
        return service.analyze_and_persist(project_id=project_id, req=payload)
    except IntelligenceError as exc:
        raise _handle_intelligence_error(exc) from exc


@router.get(
    "/projects/{project_id}/intelligence/reports",
    response_model=list[DatasetIntelligenceReport],
    summary="List versioned dataset intelligence reports for a project",
)
def list_intelligence_reports(
    project_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: DatasetIntelligenceService = Depends(get_intelligence_service),
) -> list[DatasetIntelligenceReport]:
    try:
        return service.list_reports(project_id=project_id)
    except IntelligenceError as exc:
        raise _handle_intelligence_error(exc) from exc


@router.get(
    "/projects/{project_id}/intelligence/reports/{report_id}",
    response_model=DatasetIntelligenceReport,
    summary="Get a specific versioned dataset intelligence report",
)
def get_intelligence_report(
    project_id: uuid.UUID,
    report_id: str,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: DatasetIntelligenceService = Depends(get_intelligence_service),
) -> DatasetIntelligenceReport:
    try:
        return service.get_report(project_id=project_id, report_id=report_id)
    except IntelligenceError as exc:
        raise _handle_intelligence_error(exc) from exc


@router.post(
    "/projects/{project_id}/intelligence/regenerate",
    response_model=RegenerationOutcome,
    summary="Run bounded targeted regeneration for deficient categories/records",
)
async def regenerate_deficient_records(
    project_id: uuid.UUID,
    payload: TargetedRegenerationRequest,
    _actor: User = Depends(require_project_role(CONTRIBUTE_ROLES)),
    service: DatasetIntelligenceService = Depends(get_intelligence_service),
) -> RegenerationOutcome:
    try:
        return await service.regenerate_deficient_records(project_id=project_id, req=payload)
    except IntelligenceError as exc:
        raise _handle_intelligence_error(exc) from exc
