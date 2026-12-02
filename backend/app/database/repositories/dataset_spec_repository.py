"""Repository for versioned DatasetSpecification operations."""

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database.models.dataset_spec import DatasetSpecification


class DatasetSpecRepository:
    """Encapsulates persistence queries for versioned DatasetSpecification entities."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def get_next_version(self, project_id: uuid.UUID) -> int:
        """Compute the next sequential version number for a project's specifications."""
        stmt = select(func.max(DatasetSpecification.version)).where(
            DatasetSpecification.project_id == project_id
        )
        max_version = self._db.scalar(stmt)
        return (int(max_version) + 1) if max_version is not None else 1

    def create_version(
        self,
        *,
        project_id: uuid.UUID,
        dataset_name: str,
        dataset_type: str,
        description: str,
        target_size: int | None = None,
        schema_definition: dict[str, Any] | None = None,
        taxonomy: dict[str, Any] | None = None,
        language_requirements: dict[str, Any] | None = None,
        quality_requirements: dict[str, Any] | None = None,
        generation_configuration: dict[str, Any] | None = None,
        acceptance_criteria: dict[str, Any] | None = None,
        version: int | None = None,
    ) -> DatasetSpecification:
        """Insert a new specification version without overwriting earlier versions."""
        resolved_version = version if version is not None else self.get_next_version(project_id)
        spec = DatasetSpecification(
            project_id=project_id,
            version=resolved_version,
            dataset_name=dataset_name,
            dataset_type=dataset_type,
            description=description,
            target_size=target_size,
            schema_definition=schema_definition or {},
            taxonomy=taxonomy or {},
            language_requirements=language_requirements or {},
            quality_requirements=quality_requirements or {},
            generation_configuration=generation_configuration or {},
            acceptance_criteria=acceptance_criteria or {},
        )
        self._db.add(spec)
        self._db.flush()
        self._db.refresh(spec)
        return spec

    def list_by_project(self, project_id: uuid.UUID) -> list[DatasetSpecification]:
        """List all specification versions for a project, newest first."""
        stmt = (
            select(DatasetSpecification)
            .where(DatasetSpecification.project_id == project_id)
            .order_by(DatasetSpecification.version.desc())
        )
        return list(self._db.scalars(stmt).all())

    def get_by_id(
        self,
        specification_id: uuid.UUID,
        *,
        project_id: uuid.UUID | None = None,
    ) -> DatasetSpecification | None:
        """Retrieve a specification by ID, optionally scoped to a project."""
        stmt = select(DatasetSpecification).where(DatasetSpecification.id == specification_id)
        if project_id is not None:
            stmt = stmt.where(DatasetSpecification.project_id == project_id)
        return self._db.scalar(stmt)
