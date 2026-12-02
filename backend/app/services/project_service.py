"""Business logic for project lifecycle, specifications, and workspace management."""

import uuid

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
from app.core.logging import get_logger
from app.database.models.dataset_spec import DatasetSpecification
from app.database.models.project import Project, ProjectStatus
from app.database.repositories.dataset_spec_repository import DatasetSpecRepository
from app.database.repositories.project_repository import ProjectRepository
from app.storage.exceptions import WorkspaceDeletionNotConfirmedError
from app.storage.storage_service import StorageService

logger = get_logger(__name__)


class ProjectNotFoundError(Exception):
    """Raised when a project UUID does not exist."""


class SpecificationNotFoundError(Exception):
    """Raised when a dataset specification UUID does not exist."""


class ProjectDeletionBlockedError(Exception):
    """Raised when destructive project deletion lacks explicit confirmation."""


def _to_project_response(project: Project) -> ProjectResponse:
    return ProjectResponse(
        id=project.id,
        name=project.name,
        slug=project.slug,
        description=project.description,
        category=project.category,
        status=project.status,
        storage_path=project.storage_path,
        created_at=project.created_at,
        updated_at=project.updated_at,
    )


def _to_spec_response(spec: DatasetSpecification) -> DatasetSpecResponse:
    return DatasetSpecResponse(
        id=spec.id,
        project_id=spec.project_id,
        version=spec.version,
        dataset_name=spec.dataset_name,
        dataset_type=spec.dataset_type,
        description=spec.description,
        target_size=spec.target_size,
        schema_definition=spec.schema_definition,
        taxonomy=spec.taxonomy,
        language_requirements=spec.language_requirements,
        quality_requirements=spec.quality_requirements,
        generation_configuration=spec.generation_configuration,
        acceptance_criteria=spec.acceptance_criteria,
        created_at=spec.created_at,
        updated_at=spec.updated_at,
    )


class ProjectService:
    """Coordinates transactional project persistence and filesystem workspaces."""

    def __init__(self, db: Session, storage: StorageService) -> None:
        self._db = db
        self._projects = ProjectRepository(db)
        self._specs = DatasetSpecRepository(db)
        self._storage = storage

    def _generate_unique_slug(self, name: str) -> str:
        base_slug = self._storage.build_slug(name)
        candidate = base_slug
        counter = 2
        while self._projects.slug_exists(candidate):
            candidate = f"{base_slug}-{counter}"
            counter += 1
        return candidate

    def create_project(self, payload: ProjectCreateRequest) -> ProjectResponse:
        """Create a project record and initialize its workspace atomically."""
        slug = self._generate_unique_slug(payload.name)
        workspace_created = False
        try:
            project = self._projects.create(
                name=payload.name.strip(),
                slug=slug,
                description=payload.description,
                category=payload.category.strip(),
                storage_path=slug,
            )
            workspace = self._storage.create_project_workspace(slug)
            workspace_created = True
            self._projects.update(project, storage_path=workspace.workspace_path)
            self._db.commit()
            self._db.refresh(project)
            logger.info("Created project id=%s slug=%s", project.id, project.slug)
            return _to_project_response(project)
        except Exception:
            self._db.rollback()
            if workspace_created:
                self._storage.delete_project_workspace(slug, confirm=True)
            raise

    def list_projects(
        self,
        *,
        page: int = 1,
        page_size: int = 20,
        status: ProjectStatus | None = None,
        allowed_project_ids: list[uuid.UUID] | None = None,
    ) -> PaginatedProjectsResponse:
        """Return paginated projects."""
        offset = (page - 1) * page_size
        items, total = self._projects.list_paginated(
            offset=offset,
            limit=page_size,
            status=status,
            allowed_project_ids=allowed_project_ids,
        )
        return PaginatedProjectsResponse(
            items=[_to_project_response(p) for p in items],
            total=total,
            page=page,
            page_size=page_size,
        )

    def get_project(self, project_id: uuid.UUID) -> ProjectResponse:
        """Retrieve a single project or raise ProjectNotFoundError."""
        project = self._projects.get_by_id(project_id)
        if project is None:
            raise ProjectNotFoundError(f"Project {project_id} not found")
        return _to_project_response(project)

    def update_project(
        self,
        project_id: uuid.UUID,
        payload: ProjectUpdateRequest,
    ) -> ProjectResponse:
        """Update mutable project fields inside a transaction."""
        project = self._projects.get_by_id(project_id)
        if project is None:
            raise ProjectNotFoundError(f"Project {project_id} not found")

        updated = self._projects.update(
            project,
            name=payload.name.strip() if payload.name is not None else None,
            description=payload.description,
            category=payload.category.strip() if payload.category is not None else None,
            status=payload.status,
        )
        self._db.commit()
        return _to_project_response(updated)

    def delete_project(
        self,
        project_id: uuid.UUID,
        *,
        confirm: bool = False,
        archive: bool = False,
    ) -> ProjectDeleteResponse:
        """Enforce explicit confirmation or archival when deleting a project."""
        project = self._projects.get_by_id(project_id)
        if project is None:
            raise ProjectNotFoundError(f"Project {project_id} not found")

        if not confirm and not archive:
            raise ProjectDeletionBlockedError(
                "Deleting a project requires confirm=true or archive=true"
            )

        slug = project.slug
        staged_path: str | None = None
        try:
            staged_path = self._storage.stage_project_workspace(slug)
            self._projects.delete(project)
            self._db.commit()
        except WorkspaceDeletionNotConfirmedError as exc:
            self._db.rollback()
            if staged_path is not None:
                self._storage.restore_staged_workspace(slug, staged_path)
            raise ProjectDeletionBlockedError(str(exc)) from exc
        except Exception:
            self._db.rollback()
            if staged_path is not None:
                self._storage.restore_staged_workspace(slug, staged_path)
            raise

        archived_path: str | None = staged_path
        if not archive and confirm and staged_path is not None:
            try:
                self._storage.finalize_staged_deletion(staged_path)
                archived_path = None
            except Exception as exc:
                logger.warning(
                    "Project %s deleted in DB, but failed to clean up staged directory %s: %s",
                    slug,
                    staged_path,
                    str(exc),
                )

        action = "archived" if archive else "deleted"
        return ProjectDeleteResponse(
            project_id=project_id,
            action=action,
            archived_path=archived_path,
            message=f"Project {slug} {action} successfully",
        )

    def create_specification(
        self,
        project_id: uuid.UUID,
        payload: DatasetSpecCreateRequest,
    ) -> DatasetSpecResponse:
        """Create a new versioned dataset specification for a project."""
        project = self._projects.get_by_id(project_id)
        if project is None:
            raise ProjectNotFoundError(f"Project {project_id} not found")

        spec = self._specs.create_version(
            project_id=project_id,
            dataset_name=payload.dataset_name.strip(),
            dataset_type=payload.dataset_type.strip(),
            description=payload.description,
            target_size=payload.target_size,
            schema_definition=payload.schema_definition,
            taxonomy=payload.taxonomy,
            language_requirements=payload.language_requirements,
            quality_requirements=payload.quality_requirements,
            generation_configuration=payload.generation_configuration,
            acceptance_criteria=payload.acceptance_criteria,
        )
        self._db.commit()
        return _to_spec_response(spec)

    def list_specifications(self, project_id: uuid.UUID) -> list[DatasetSpecResponse]:
        """List all specification versions for a project."""
        if self._projects.get_by_id(project_id) is None:
            raise ProjectNotFoundError(f"Project {project_id} not found")
        specs = self._specs.list_by_project(project_id)
        return [_to_spec_response(s) for s in specs]

    def get_specification(
        self,
        project_id: uuid.UUID,
        specification_id: uuid.UUID,
    ) -> DatasetSpecResponse:
        """Retrieve a specific specification version belonging to a project."""
        if self._projects.get_by_id(project_id) is None:
            raise ProjectNotFoundError(f"Project {project_id} not found")
        spec = self._specs.get_by_id(specification_id, project_id=project_id)
        if spec is None:
            raise SpecificationNotFoundError(
                f"Specification {specification_id} not found for project {project_id}"
            )
        return _to_spec_response(spec)

    def get_project_storage(self, project_id: uuid.UUID) -> ProjectStorageResponse:
        """Return workspace storage usage and file metadata for a project."""
        project = self._projects.get_by_id(project_id)
        if project is None:
            raise ProjectNotFoundError(f"Project {project_id} not found")
        usage = self._storage.get_project_storage_usage(project.slug)
        files = self._storage.list_files(project.slug) if usage.exists else []
        return ProjectStorageResponse(usage=usage, files=files)
