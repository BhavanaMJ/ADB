"""WorkflowEvent ORM model for recording state transitions and audit events."""

import uuid
from typing import TYPE_CHECKING, Any

from sqlalchemy import JSON, ForeignKey, Index, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database.base import Base, TimestampMixin, UUIDPrimaryKeyMixin

if TYPE_CHECKING:
    from app.database.models.workflow_run import WorkflowRun


class WorkflowEvent(UUIDPrimaryKeyMixin, TimestampMixin, Base):
    """Audit event recorded during workflow execution and transitions."""

    __tablename__ = "workflow_events"
    __table_args__ = (
        Index("ix_workflow_events_workflow_run_id", "workflow_run_id"),
        Index("ix_workflow_events_event_type", "event_type"),
    )

    workflow_run_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("workflow_runs.id", ondelete="CASCADE"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    stage: Mapped[str | None] = mapped_column(String(64), nullable=True)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    workflow_run: Mapped["WorkflowRun"] = relationship("WorkflowRun", back_populates="events")
