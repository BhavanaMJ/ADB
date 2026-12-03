"""WorkflowRun ORM model and workflow lifecycle status enumeration."""

import uuid
from datetime import datetime
from enum import Enum
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, Boolean, ForeignKey, Index, Integer, String, Uuid
from sqlalchemy import Enum as SAEnum
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, TimestampMixin, UTCDateTime, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.database.models.agent_run import AgentRun
    from app.database.models.workflow_event import WorkflowEvent


class WorkflowStatus(str, Enum):
    """Canonical lifecycle statuses for a LangGraph dataset workflow run."""

    PENDING = "pending"
    RUNNING = "running"
    RECOVERING = "recovering"
    WAITING_FOR_INPUT = "waiting_for_input"
    COMPLETED = "completed"
    COMPLETED_WITH_WARNINGS = "completed_with_warnings"
    FAILED = "failed"
    CANCELLED = "cancelled"


class WorkflowRun(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Persistent execution record for a dataset production workflow."""

    __tablename__ = "workflow_runs"
    __table_args__ = (
        Index("ix_workflow_runs_project_id", "project_id"),
        Index("ix_workflow_runs_specification_id", "specification_id"),
        Index("ix_workflow_runs_status", "status"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("projects.id", ondelete="CASCADE"),
        nullable=False,
    )
    specification_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("dataset_specifications.id", ondelete="CASCADE"),
        nullable=False,
    )
    status: Mapped[WorkflowStatus] = mapped_column(
        SAEnum(WorkflowStatus, name="workflow_status", native_enum=False),
        default=WorkflowStatus.PENDING,
        nullable=False,
    )
    current_stage: Mapped[str | None] = mapped_column(String(64), nullable=True)
    revision_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    max_revisions: Mapped[int] = mapped_column(Integer, nullable=False, default=2)
    enable_targeted_regeneration: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False
    )
    cancellation_requested: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)

    clarification_request: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    human_decision: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    warnings: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    errors: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    output_summary: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    acquired_source_item_ids: Mapped[list[str]] = mapped_column(
        JSON, nullable=False, default=list
    )

    started_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    worker_id: Mapped[str | None] = mapped_column(String(128), nullable=True, index=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        UTCDateTime, nullable=True, index=True
    )
    heartbeat_at: Mapped[datetime | None] = mapped_column(UTCDateTime, nullable=True)

    agent_runs: Mapped[list["AgentRun"]] = relationship(
        "AgentRun",
        back_populates="workflow_run",
        cascade="all, delete-orphan",
        order_by="AgentRun.created_at.asc()",
    )
    events: Mapped[list["WorkflowEvent"]] = relationship(
        "WorkflowEvent",
        back_populates="workflow_run",
        cascade="all, delete-orphan",
        order_by="WorkflowEvent.created_at.asc()",
    )
