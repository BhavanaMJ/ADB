"""SQLAlchemy ORM models for Phase 5 acquisition runs and acquired source items."""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import (
    Base,
    TimestampMixin,
    UTCDateTime,
    UUIDPrimaryKeyMixin,
    utc_now,
)


class AcquisitionRun(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persisted record of a user-initiated source acquisition or local import run."""

    __tablename__ = "acquisition_runs"
    __table_args__ = (
        Index("ix_acquisition_runs_project_status", "project_id", "status"),
        Index("ix_acquisition_runs_project_provider", "project_id", "provider"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    search_query: Mapped[str] = mapped_column(String(512), default="", nullable=False)
    filter_summary: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="acquiring", nullable=False)
    selected_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    acquired_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    failed_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    rejected_count: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    manifest_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    manifest_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    started_at: Mapped[datetime] = mapped_column(UTCDateTime, default=utc_now, nullable=False)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    error_summary: Mapped[list[str]] = mapped_column(JSON, default=list, nullable=False)

    items: Mapped[list["AcquiredSourceItem"]] = relationship(
        "AcquiredSourceItem",
        back_populates="acquisition_run",
        cascade="all, delete-orphan",
    )


class AcquiredSourceItem(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persisted metadata and provenance reference for an acquired or imported item."""

    __tablename__ = "acquired_source_items"
    __table_args__ = (
        Index("ix_acquired_items_project_status", "project_id", "acquisition_status"),
        Index(
            "ix_acquired_items_provider_id",
            "project_id",
            "provider",
            "provider_item_id",
        ),
        UniqueConstraint(
            "project_id",
            "provider",
            "provider_item_id",
            "file_checksum",
            name="uq_acquired_item_dedup",
        ),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    acquisition_run_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("acquisition_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    provider: Mapped[str] = mapped_column(String(64), nullable=False)
    provider_item_id: Mapped[str] = mapped_column(String(256), nullable=False)
    title: Mapped[str] = mapped_column(String(512), nullable=False)
    creator: Mapped[str | None] = mapped_column(String(256), nullable=True)
    source_page_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    original_media_url: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    media_type: Mapped[str] = mapped_column(String(64), default="unknown", nullable=False)
    mime_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    acquisition_status: Mapped[str] = mapped_column(String(32), nullable=False)
    license_evidence_status: Mapped[str] = mapped_column(
        String(32), default="unknown", nullable=False
    )
    rights_review_required: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    commercial_ready: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    release_ready: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    relative_storage_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    provenance_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    file_checksum: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    file_size_bytes: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    source_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    provenance_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict, nullable=False)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)

    acquisition_run: Mapped[AcquisitionRun] = relationship(
        "AcquisitionRun", back_populates="items"
    )

