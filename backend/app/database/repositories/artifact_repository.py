"""Repository for DatasetArtifact persistence and idempotent upserts."""

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.database.models.dataset_artifact import ArtifactType, DatasetArtifact


class DatasetArtifactRepository:
    """Data-access layer for DatasetArtifact entities."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def upsert_artifact(
        self,
        *,
        project_id: uuid.UUID,
        workflow_run_id: uuid.UUID,
        artifact_type: ArtifactType,
        artifact_format: str,
        relative_path: str,
        filename: str,
        mime_type: str,
        file_size: int,
        sha256_checksum: str,
        record_count: int | None = None,
        summary_metadata: dict[str, Any] | None = None,
    ) -> DatasetArtifact:
        """Create or idempotently update an artifact record keyed by (workflow_run_id, path)."""
        existing = self.get_by_workflow_and_path(workflow_run_id, relative_path)
        if existing is not None:
            checksum_changed = existing.sha256_checksum != sha256_checksum
            existing.artifact_type = artifact_type
            existing.artifact_format = artifact_format
            existing.filename = filename
            existing.mime_type = mime_type
            existing.file_size = file_size
            existing.sha256_checksum = sha256_checksum
            existing.record_count = record_count
            existing.summary_metadata = dict(summary_metadata or {})
            if checksum_changed:
                existing.version += 1
            self._db.flush()
            self._db.refresh(existing)
            return existing

        artifact = DatasetArtifact(
            project_id=project_id,
            workflow_run_id=workflow_run_id,
            artifact_type=artifact_type,
            artifact_format=artifact_format,
            relative_path=relative_path,
            filename=filename,
            mime_type=mime_type,
            file_size=file_size,
            sha256_checksum=sha256_checksum,
            record_count=record_count,
            summary_metadata=dict(summary_metadata or {}),
            version=1,
        )
        self._db.add(artifact)
        self._db.flush()
        self._db.refresh(artifact)
        return artifact

    def get_by_id(self, artifact_id: uuid.UUID) -> DatasetArtifact | None:
        """Fetch an artifact by primary key."""
        return self._db.get(DatasetArtifact, artifact_id)

    def get_by_workflow_and_path(
        self,
        workflow_run_id: uuid.UUID,
        relative_path: str,
    ) -> DatasetArtifact | None:
        """Fetch an artifact by workflow run ID and relative path."""
        stmt = select(DatasetArtifact).where(
            DatasetArtifact.workflow_run_id == workflow_run_id,
            DatasetArtifact.relative_path == relative_path,
        )
        return self._db.execute(stmt).scalar_one_or_none()

    def list_by_project(self, project_id: uuid.UUID) -> list[DatasetArtifact]:
        """List all artifacts belonging to a project, newest first."""
        stmt = (
            select(DatasetArtifact)
            .where(DatasetArtifact.project_id == project_id)
            .order_by(DatasetArtifact.created_at.desc(), DatasetArtifact.relative_path.asc())
        )
        return list(self._db.execute(stmt).scalars().all())

    def list_by_workflow(self, workflow_run_id: uuid.UUID) -> list[DatasetArtifact]:
        """List all artifacts belonging to a workflow run."""
        stmt = (
            select(DatasetArtifact)
            .where(DatasetArtifact.workflow_run_id == workflow_run_id)
            .order_by(DatasetArtifact.created_at.asc(), DatasetArtifact.relative_path.asc())
        )
        return list(self._db.execute(stmt).scalars().all())
