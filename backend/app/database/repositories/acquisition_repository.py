"""Repository for Phase 5 AcquisitionRun and AcquiredSourceItem persistence."""

import uuid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.acquisition.models import AcquisitionStatus
from app.database.models.acquisition import AcquiredSourceItem, AcquisitionRun


class AcquisitionRepository:
    """Data access helpers for acquisition runs and acquired source items."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def create_run(self, run: AcquisitionRun) -> AcquisitionRun:
        self._db.add(run)
        self._db.flush()
        return run

    def get_run(self, run_id: uuid.UUID) -> AcquisitionRun | None:
        return self._db.get(AcquisitionRun, run_id)

    def list_runs_for_project(
        self, project_id: uuid.UUID, *, limit: int = 50, offset: int = 0
    ) -> list[AcquisitionRun]:
        stmt = (
            select(AcquisitionRun)
            .where(AcquisitionRun.project_id == project_id)
            .order_by(AcquisitionRun.created_at.desc())
            .limit(limit)
            .offset(offset)
        )
        return list(self._db.scalars(stmt).all())

    def add_item(self, item: AcquiredSourceItem) -> AcquiredSourceItem:
        self._db.add(item)
        self._db.flush()
        return item

    def get_item(self, item_id: uuid.UUID) -> AcquiredSourceItem | None:
        return self._db.get(AcquiredSourceItem, item_id)

    def list_items_for_project(
        self,
        project_id: uuid.UUID,
        *,
        status: str | None = None,
        limit: int = 100,
        offset: int = 0,
    ) -> list[AcquiredSourceItem]:
        stmt = select(AcquiredSourceItem).where(AcquiredSourceItem.project_id == project_id)
        if status is not None:
            stmt = stmt.where(AcquiredSourceItem.acquisition_status == status)
        stmt = stmt.order_by(AcquiredSourceItem.created_at.desc()).limit(limit).offset(offset)
        return list(self._db.scalars(stmt).all())

    def list_items_by_ids(
        self, project_id: uuid.UUID, item_ids: list[uuid.UUID]
    ) -> list[AcquiredSourceItem]:
        if not item_ids:
            return []
        stmt = select(AcquiredSourceItem).where(
            AcquiredSourceItem.project_id == project_id,
            AcquiredSourceItem.id.in_(item_ids),
        )
        return list(self._db.scalars(stmt).all())

    def find_acquired_duplicate(
        self,
        *,
        project_id: uuid.UUID,
        provider: str,
        provider_item_id: str | None = None,
        file_checksum: str | None = None,
    ) -> AcquiredSourceItem | None:
        """Find an existing acquired item in the same project by provider ID or SHA-256."""
        if provider_item_id:
            stmt = select(AcquiredSourceItem).where(
                AcquiredSourceItem.project_id == project_id,
                AcquiredSourceItem.provider == provider,
                AcquiredSourceItem.provider_item_id == provider_item_id,
                AcquiredSourceItem.acquisition_status == AcquisitionStatus.ACQUIRED.value,
            )
            found = self._db.scalars(stmt).first()
            if found is not None:
                return found
        if file_checksum:
            stmt_sha = select(AcquiredSourceItem).where(
                AcquiredSourceItem.project_id == project_id,
                AcquiredSourceItem.file_checksum == file_checksum,
                AcquiredSourceItem.acquisition_status == AcquisitionStatus.ACQUIRED.value,
            )
            return self._db.scalars(stmt_sha).first()
        return None

