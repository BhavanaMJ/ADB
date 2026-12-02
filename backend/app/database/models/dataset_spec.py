"""DatasetSpecification ORM model with versioned specifications per project."""

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, ForeignKey, Index, Integer, String, Text, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.database.models.project import Project


class DatasetSpecification(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Versioned dataset specification belonging to a project."""

    __tablename__ = "dataset_specifications"
    __table_args__ = (
        UniqueConstraint("project_id", "version", name="uq_dataset_spec_project_version"),
        Index("ix_dataset_specifications_project_id", "project_id"),
        Index("ix_dataset_specifications_dataset_type", "dataset_type"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    dataset_name: Mapped[str] = mapped_column(String(200), nullable=False)
    dataset_type: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    target_size: Mapped[int | None] = mapped_column(Integer, nullable=True)

    schema_definition: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    taxonomy: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    language_requirements: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    quality_requirements: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    generation_configuration: Mapped[dict[str, Any]] = mapped_column(
        JSON, nullable=False, default=dict
    )
    acceptance_criteria: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    project: Mapped["Project"] = relationship("Project", back_populates="specifications")
