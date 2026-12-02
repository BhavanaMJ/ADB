"""Repository for WorkflowRun, AgentRun, and WorkflowEvent persistence."""

import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.database.models.agent_run import AgentRun
from app.database.models.workflow_event import WorkflowEvent
from app.database.models.workflow_run import WorkflowRun, WorkflowStatus

ACTIVE_WORKFLOW_STATUSES = (
    WorkflowStatus.PENDING,
    WorkflowStatus.RUNNING,
    WorkflowStatus.WAITING_FOR_INPUT,
)


class WorkflowRepository:
    """Encapsulates persistence queries for workflow runs, agent runs, and events."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def create_workflow_run(
        self,
        *,
        project_id: uuid.UUID,
        specification_id: uuid.UUID,
        max_revisions: int = 2,
    ) -> WorkflowRun:
        """Create and flush a new pending WorkflowRun."""
        run = WorkflowRun(
            project_id=project_id,
            specification_id=specification_id,
            status=WorkflowStatus.PENDING,
            max_revisions=max_revisions,
        )
        self._db.add(run)
        self._db.flush()
        self._db.refresh(run)
        return run

    def get_by_id(self, workflow_run_id: uuid.UUID) -> WorkflowRun | None:
        """Retrieve a WorkflowRun by UUID."""
        return self._db.get(WorkflowRun, workflow_run_id)

    def get_active_for_spec(
        self,
        *,
        project_id: uuid.UUID,
        specification_id: uuid.UUID,
    ) -> WorkflowRun | None:
        """Return an active (pending/running/waiting) workflow for the given spec if any."""
        stmt = select(WorkflowRun).where(
            WorkflowRun.project_id == project_id,
            WorkflowRun.specification_id == specification_id,
            WorkflowRun.status.in_(ACTIVE_WORKFLOW_STATUSES),
        )
        return self._db.scalar(stmt)

    def list_by_project(self, project_id: uuid.UUID) -> list[WorkflowRun]:
        """List all workflow runs for a project, newest first."""
        stmt = (
            select(WorkflowRun)
            .where(WorkflowRun.project_id == project_id)
            .order_by(WorkflowRun.created_at.desc())
        )
        return list(self._db.scalars(stmt).all())

    def list_pending(self, *, limit: int = 20) -> list[WorkflowRun]:
        """Return persisted pending workflows ready to be claimed, oldest first."""
        stmt = (
            select(WorkflowRun)
            .where(
                WorkflowRun.status == WorkflowStatus.PENDING,
                WorkflowRun.cancellation_requested.is_(False),
            )
            .order_by(WorkflowRun.created_at.asc())
            .limit(limit)
        )
        return list(self._db.scalars(stmt).all())

    def list_interrupted_running(self) -> list[WorkflowRun]:
        """Return workflows still marked RUNNING (e.g., after an unexpected restart)."""
        stmt = (
            select(WorkflowRun)
            .where(WorkflowRun.status == WorkflowStatus.RUNNING)
            .order_by(WorkflowRun.created_at.asc())
        )
        return list(self._db.scalars(stmt).all())

    def claim_pending_workflow(self, workflow_run_id: uuid.UUID) -> WorkflowRun | None:
        """Atomically claim a PENDING workflow for execution; returns None if already claimed."""
        now = datetime.now(timezone.utc)
        stmt = (
            update(WorkflowRun)
            .where(
                WorkflowRun.id == workflow_run_id,
                WorkflowRun.status == WorkflowStatus.PENDING,
                WorkflowRun.cancellation_requested.is_(False),
            )
            .values(
                status=WorkflowStatus.RUNNING,
                started_at=now,
                clarification_request=None,
                updated_at=now,
            )
        )
        result = self._db.execute(stmt)
        if result.rowcount != 1:  # type: ignore[attr-defined]
            self._db.rollback()
            return None
        self._db.flush()
        run = self.get_by_id(workflow_run_id)
        if run is not None:
            self._db.refresh(run)
        return run

    def update_workflow_run(
        self,
        run: WorkflowRun,
        *,
        status: WorkflowStatus | None = None,
        current_stage: str | None = None,
        revision_count: int | None = None,
        cancellation_requested: bool | None = None,
        clarification_request: dict[str, Any] | None = None,
        clear_clarification: bool = False,
        human_decision: dict[str, Any] | None = None,
        warnings: list[str] | None = None,
        errors: list[str] | None = None,
        output_summary: dict[str, Any] | None = None,
        started_at: datetime | None = None,
        completed_at: datetime | None = None,
    ) -> WorkflowRun:
        """Update fields on an existing WorkflowRun and flush."""
        if status is not None:
            run.status = status
        if current_stage is not None:
            run.current_stage = current_stage
        if revision_count is not None:
            run.revision_count = revision_count
        if cancellation_requested is not None:
            run.cancellation_requested = cancellation_requested
        if clear_clarification:
            run.clarification_request = None
        elif clarification_request is not None:
            run.clarification_request = clarification_request
        if human_decision is not None:
            run.human_decision = human_decision
        if warnings is not None:
            run.warnings = warnings
        if errors is not None:
            run.errors = errors
        if output_summary is not None:
            run.output_summary = output_summary
        if started_at is not None:
            run.started_at = started_at
        if completed_at is not None:
            run.completed_at = completed_at
        self._db.flush()
        self._db.refresh(run)
        return run

    def add_agent_run(
        self,
        *,
        workflow_run_id: uuid.UUID,
        agent_name: str,
        stage_order: int,
        attempt: int,
        status: str,
        input_summary: dict[str, Any],
        output_summary: dict[str, Any],
        warnings: list[str],
        errors: list[str],
        model_provider: str | None,
        model_name: str | None,
        prompt_version: str | None,
        usage_metadata: dict[str, Any],
        duration_ms: float,
        started_at: datetime,
        completed_at: datetime,
    ) -> AgentRun:
        """Record an executed AgentRun."""
        record = AgentRun(
            workflow_run_id=workflow_run_id,
            agent_name=agent_name,
            stage_order=stage_order,
            attempt=attempt,
            status=status,
            input_summary=input_summary,
            output_summary=output_summary,
            warnings=warnings,
            errors=errors,
            model_provider=model_provider,
            model_name=model_name,
            prompt_version=prompt_version,
            usage_metadata=usage_metadata,
            duration_ms=duration_ms,
            started_at=started_at,
            completed_at=completed_at,
        )
        self._db.add(record)
        self._db.flush()
        self._db.refresh(record)
        return record

    def list_agent_runs(self, workflow_run_id: uuid.UUID) -> list[AgentRun]:
        """List all AgentRun records for a workflow run."""
        stmt = (
            select(AgentRun)
            .where(AgentRun.workflow_run_id == workflow_run_id)
            .order_by(AgentRun.created_at.asc())
        )
        return list(self._db.scalars(stmt).all())

    def add_event(
        self,
        *,
        workflow_run_id: uuid.UUID,
        event_type: str,
        message: str,
        stage: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> WorkflowEvent:
        """Record a WorkflowEvent."""
        event = WorkflowEvent(
            workflow_run_id=workflow_run_id,
            event_type=event_type,
            stage=stage,
            message=message,
            payload=payload or {},
        )
        self._db.add(event)
        self._db.flush()
        self._db.refresh(event)
        return event

    def list_events(self, workflow_run_id: uuid.UUID) -> list[WorkflowEvent]:
        """List all WorkflowEvent records for a workflow run."""
        stmt = (
            select(WorkflowEvent)
            .where(WorkflowEvent.workflow_run_id == workflow_run_id)
            .order_by(WorkflowEvent.created_at.asc())
        )
        return list(self._db.scalars(stmt).all())
