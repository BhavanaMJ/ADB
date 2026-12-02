"""Repository for Project database operations."""

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.database.models.project import Project, ProjectStatus


class ProjectRepository:
    """Encapsulates persistence queries for Project entities."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def create(
        self,
        *,
        name: str,
        slug: str,
        category: str,
        storage_path: str,
        description: str | None = None,
        status: ProjectStatus = ProjectStatus.DRAFT,
    ) -> Project:
        """Create and flush a new Project record."""
        project = Project(
            name=name,
            slug=slug,
            description=description,
            category=category,
            status=status,
            storage_path=storage_path,
        )
        self._db.add(project)
        self._db.flush()
        self._db.refresh(project)
        return project

    def get_by_id(self, project_id: uuid.UUID) -> Project | None:
        """Retrieve a project by UUID primary key."""
        return self._db.get(Project, project_id)

    def get_by_slug(self, slug: str) -> Project | None:
        """Retrieve a project by its unique slug."""
        stmt = select(Project).where(Project.slug == slug)
        return self._db.scalar(stmt)

    def slug_exists(self, slug: str) -> bool:
        """Return True if a project with the given slug already exists."""
        stmt = select(func.count(Project.id)).where(Project.slug == slug)
        count = self._db.scalar(stmt)
        return bool(count and count > 0)

    def list_paginated(
        self,
        *,
        offset: int = 0,
        limit: int = 20,
        status: ProjectStatus | None = None,
        allowed_project_ids: list[uuid.UUID] | None = None,
    ) -> tuple[list[Project], int]:
        """Return a page of projects ordered by creation time descending and total count."""
        base_stmt = select(Project)
        count_stmt = select(func.count(Project.id))

        if allowed_project_ids is not None:
            if not allowed_project_ids:
                return [], 0
            base_stmt = base_stmt.where(Project.id.in_(allowed_project_ids))
            count_stmt = count_stmt.where(Project.id.in_(allowed_project_ids))

        if status is not None:
            base_stmt = base_stmt.where(Project.status == status)
            count_stmt = count_stmt.where(Project.status == status)

        total = self._db.scalar(count_stmt) or 0
        items = list(
            self._db.scalars(
                base_stmt.order_by(Project.created_at.desc()).offset(offset).limit(limit)
            ).all()
        )
        return items, int(total)

    def update(
        self,
        project: Project,
        *,
        name: str | None = None,
        description: str | None = None,
        category: str | None = None,
        status: ProjectStatus | None = None,
        storage_path: str | None = None,
    ) -> Project:
        """Update mutable fields on an existing Project and flush."""
        if name is not None:
            project.name = name
        if description is not None:
            project.description = description
        if category is not None:
            project.category = category
        if status is not None:
            project.status = status
        if storage_path is not None:
            project.storage_path = storage_path
        self._db.flush()
        self._db.refresh(project)
        return project

    def delete(self, project: Project) -> None:
        """Delete a Project record from the database."""
        self._db.delete(project)
        self._db.flush()
