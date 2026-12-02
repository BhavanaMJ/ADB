"""Project ORM model and lifecycle status enumeration."""

from enum import Enum
from typing import TYPE_CHECKING

from sqlalchemy import Enum as SAEnum
from sqlalchemy import Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.database.models.dataset_spec import DatasetSpecification


class ProjectStatus(str, Enum):
    """Allowed lifecycle statuses for an ADB dataset project."""

    DRAFT = "DRAFT"
    RESEARCHING = "RESEARCHING"
    ARCHITECTURE_PENDING = "ARCHITECTURE_PENDING"
    READY_FOR_GENERATION = "READY_FOR_GENERATION"
    GENERATING = "GENERATING"
    VALIDATING = "VALIDATING"
    BENCHMARKING = "BENCHMARKING"
    AUDITING = "AUDITING"
    PACKAGING = "PACKAGING"
    CHATGPT_REVIEW_PENDING = "CHATGPT_REVIEW_PENDING"
    HUMAN_RELEASE_APPROVAL = "HUMAN_RELEASE_APPROVAL"
    RELEASED = "RELEASED"
    PAUSED = "PAUSED"
    FAILED = "FAILED"
    REJECTED = "REJECTED"
    CANCELLED = "CANCELLED"


class Project(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Database entity representing a dataset production project."""

    __tablename__ = "projects"
    __table_args__ = (
        Index("ix_projects_status", "status"),
        Index("ix_projects_category", "category"),
    )

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    slug: Mapped[str] = mapped_column(String(220), unique=True, nullable=False, index=True)
    description: Mapped[str | None] = mapped_column(Text, nullable=True)
    category: Mapped[str] = mapped_column(String(100), nullable=False)
    status: Mapped[ProjectStatus] = mapped_column(
        SAEnum(ProjectStatus, name="project_status", native_enum=False),
        default=ProjectStatus.DRAFT,
        nullable=False,
    )
    storage_path: Mapped[str] = mapped_column(String(500), nullable=False)

    specifications: Mapped[list["DatasetSpecification"]] = relationship(
        "DatasetSpecification",
        back_populates="project",
        cascade="all, delete-orphan",
        order_by="DatasetSpecification.version.desc()",
    )
