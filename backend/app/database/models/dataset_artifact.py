"""DatasetArtifact ORM model and artifact type enumeration."""

import uuid
from enum import Enum
from typing import Any

from sqlalchemy import JSON, ForeignKey, Index, Integer, String, UniqueConstraint, Uuid
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin


class ArtifactType(str, Enum):
    """Canonical artifact categories across the dataset lifecycle."""

    GENERATION = "generation"
    QUALITY = "quality"
    BENCHMARK = "benchmark"
    INTELLIGENCE = "intelligence"
    PACKAGING = "packaging"
    CHATGPT_REVIEW = "chatgpt_review"
    RELEASE = "release"


class DatasetArtifact(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persistent metadata record for generated, validated, benchmarked, or exported artifacts."""

    __tablename__ = "dataset_artifacts"
    __table_args__ = (
        UniqueConstraint(
            "workflow_run_id",
            "relative_path",
            name="uq_dataset_artifacts_workflow_path",
        ),
        Index("ix_dataset_artifacts_project_id", "project_id"),
        Index("ix_dataset_artifacts_workflow_run_id", "workflow_run_id"),
        Index("ix_dataset_artifacts_artifact_type", "artifact_type"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    workflow_run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workflow_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    artifact_type: Mapped[ArtifactType] = mapped_column(
        SAEnum(ArtifactType, name="artifact_type", native_enum=False),
        nullable=False,
    )
    artifact_format: Mapped[str] = mapped_column(String(64), nullable=False)
    relative_path: Mapped[str] = mapped_column(String(512), nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    file_size: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    sha256_checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    record_count: Mapped[int | None] = mapped_column(Integer, nullable=True)
    summary_metadata: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

