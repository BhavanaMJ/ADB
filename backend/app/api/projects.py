"""REST API endpoints for Project management, specifications, and storage."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.api.schemas import (
    DatasetSpecCreateRequest,
    DatasetSpecResponse,
    PaginatedProjectsResponse,
    ProjectCreateRequest,
    ProjectDeleteResponse,
    ProjectResponse,
    ProjectStorageResponse,
    ProjectUpdateRequest,
)
from app.auth.dependencies import (
    ALL_PROJECT_ROLES,
    CONTRIBUTE_ROLES,
    OWNER_ROLES,
    get_current_user,
    require_authenticated_mutation,
    require_project_role,
)
from app.auth.service import AuthService
from app.database.models.auth import User
from app.database.models.project import ProjectStatus
from app.database.session import get_db
from app.services.project_service import (
    ProjectDeletionBlockedError,
    ProjectNotFoundError,
    ProjectService,
    SpecificationNotFoundError,
)
from app.storage.exceptions import InvalidSlugError, StorageError
from app.storage.storage_service import StorageService, get_storage_service

router = APIRouter(prefix="/projects", tags=["projects"])


def get_project_service(
    db: Session = Depends(get_db),
    storage: StorageService = Depends(get_storage_service),
) -> ProjectService:
    """FastAPI dependency constructing ProjectService."""
    return ProjectService(db=db, storage=storage)


@router.post(
    "",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new project and initialize its workspace",
)
def create_project(
    payload: ProjectCreateRequest,
    current_user: User = Depends(require_authenticated_mutation),
    db: Session = Depends(get_db),
    service: ProjectService = Depends(get_project_service),
) -> ProjectResponse:
    """Create a project record and corresponding local filesystem workspace."""
    try:
        created = service.create_project(payload)
        AuthService(db).ensure_creator_ownership(project_id=created.id, user_id=current_user.id)
        return created
    except InvalidSlugError as exc:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=str(exc),
        ) from exc
    except StorageError as exc:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Failed to initialize project storage workspace",
        ) from exc


@router.get(
    "",
    response_model=PaginatedProjectsResponse,
    summary="List projects with pagination",
)
def list_projects(
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=20, ge=1, le=100),
    project_status: ProjectStatus | None = Query(default=None, alias="status"),
    current_user: User = Depends(get_current_user),
    db: Session = Depends(get_db),
    service: ProjectService = Depends(get_project_service),
) -> PaginatedProjectsResponse:
    """List projects ordered by creation date descending."""
    allowed = AuthService(db).get_user_project_ids(current_user)
    return service.list_projects(
        page=page, page_size=page_size, status=project_status, allowed_project_ids=allowed
    )


@router.get(
    "/{project_id}",
    response_model=ProjectResponse,
    summary="Get project details",
)
def get_project(
    project_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: ProjectService = Depends(get_project_service),
) -> ProjectResponse:
    """Retrieve a single project by UUID."""
    try:
        return service.get_project(project_id)
    except ProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.patch(
    "/{project_id}",
    response_model=ProjectResponse,
    summary="Update project metadata or status",
)
def update_project(
    project_id: uuid.UUID,
    payload: ProjectUpdateRequest,
    _actor: User = Depends(require_project_role(OWNER_ROLES)),
    service: ProjectService = Depends(get_project_service),
) -> ProjectResponse:
    """Update mutable project fields."""
    try:
        return service.update_project(project_id, payload)
    except ProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete(
    "/{project_id}",
    response_model=ProjectDeleteResponse,
    summary="Delete or archive a project (requires explicit confirmation)",
)
def delete_project(
    project_id: uuid.UUID,
    confirm: bool = Query(default=False, description="Explicit confirmation for permanent delete"),
    archive: bool = Query(default=False, description="Archive workspace instead of deleting"),
    _actor: User = Depends(require_project_role(OWNER_ROLES)),
    service: ProjectService = Depends(get_project_service),
) -> ProjectDeleteResponse:
    """Delete or archive a project with explicit human confirmation."""
    try:
        return service.delete_project(project_id, confirm=confirm, archive=archive)
    except ProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ProjectDeletionBlockedError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post(
    "/{project_id}/specifications",
    response_model=DatasetSpecResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new dataset specification version",
)
def create_specification(
    project_id: uuid.UUID,
    payload: DatasetSpecCreateRequest,
    _actor: User = Depends(require_project_role(CONTRIBUTE_ROLES)),
    service: ProjectService = Depends(get_project_service),
) -> DatasetSpecResponse:
    """Create a new versioned dataset specification without overwriting earlier versions."""
    try:
        return service.create_specification(project_id, payload)
    except ProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get(
    "/{project_id}/specifications",
    response_model=list[DatasetSpecResponse],
    summary="List all specification versions for a project",
)
def list_specifications(
    project_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: ProjectService = Depends(get_project_service),
) -> list[DatasetSpecResponse]:
    """List all specification versions for a project."""
    try:
        return service.list_specifications(project_id)
    except ProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get(
    "/{project_id}/specifications/{specification_id}",
    response_model=DatasetSpecResponse,
    summary="Get a specific dataset specification version",
)
def get_specification(
    project_id: uuid.UUID,
    specification_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: ProjectService = Depends(get_project_service),
) -> DatasetSpecResponse:
    """Retrieve a single dataset specification by UUID."""
    try:
        return service.get_specification(project_id, specification_id)
    except (ProjectNotFoundError, SpecificationNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get(
    "/{project_id}/storage",
    response_model=ProjectStorageResponse,
    summary="Inspect project workspace storage usage and files",
)
def get_project_storage(
    project_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: ProjectService = Depends(get_project_service),
) -> ProjectStorageResponse:
    """Return workspace storage usage and file listing."""
    try:
        return service.get_project_storage(project_id)
    except ProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
