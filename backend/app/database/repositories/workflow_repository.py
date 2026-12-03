"""Repository for WorkflowRun, AgentRun, and WorkflowEvent persistence."""

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import case, func, literal, or_, select, update
from sqlalchemy.orm import Session

from app.database.models.agent_run import AgentRun
from app.database.models.workflow_event import WorkflowEvent
from app.database.models.workflow_run import WorkflowRun, WorkflowStatus

ACTIVE_WORKFLOW_STATUSES = (
    WorkflowStatus.PENDING,
    WorkflowStatus.RUNNING,
    WorkflowStatus.RECOVERING,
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
        enable_targeted_regeneration: bool = False,
        acquired_source_item_ids: list[str] | None = None,
    ) -> WorkflowRun:
        """Create and flush a new pending WorkflowRun."""
        run = WorkflowRun(
            project_id=project_id,
            specification_id=specification_id,
            status=WorkflowStatus.PENDING,
            max_revisions=max_revisions,
            enable_targeted_regeneration=bool(enable_targeted_regeneration),
            acquired_source_item_ids=list(acquired_source_item_ids or []),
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

    def list_expired_running(self, *, now: datetime | None = None) -> list[WorkflowRun]:
        """Return RUNNING or RECOVERING workflows whose lease is missing or expired."""
        current = now or datetime.now(timezone.utc)
        stmt = (
            select(WorkflowRun)
            .where(
                WorkflowRun.status.in_((WorkflowStatus.RUNNING, WorkflowStatus.RECOVERING)),
                or_(
                    WorkflowRun.lease_expires_at.is_(None),
                    WorkflowRun.lease_expires_at <= current,
                ),
            )
            .order_by(WorkflowRun.created_at.asc())
        )
        return list(self._db.scalars(stmt).all())

    def claim_for_recovery(
        self,
        workflow_run_id: uuid.UUID,
        *,
        recovery_worker_id: str,
        expected_status: WorkflowStatus,
        expected_worker_id: str | None,
        recovery_lease_seconds: float = 30.0,
        now: datetime | None = None,
    ) -> bool:
        """Atomically claim an expired RUNNING or RECOVERING workflow for recovery."""
        current = now or datetime.now(timezone.utc)
        lease_until = current + timedelta(seconds=recovery_lease_seconds)
        worker_cond = (
            WorkflowRun.worker_id == expected_worker_id
            if expected_worker_id is not None
            else WorkflowRun.worker_id.is_(None)
        )
        stmt = (
            update(WorkflowRun)
            .where(
                WorkflowRun.id == workflow_run_id,
                WorkflowRun.status == expected_status,
                WorkflowRun.status.in_((WorkflowStatus.RUNNING, WorkflowStatus.RECOVERING)),
                worker_cond,
                or_(
                    WorkflowRun.lease_expires_at.is_(None),
                    WorkflowRun.lease_expires_at <= current,
                ),
            )
            .values(
                status=WorkflowStatus.RECOVERING,
                worker_id=recovery_worker_id,
                lease_expires_at=lease_until,
                heartbeat_at=current,
                updated_at=current,
            )
        )
        result = self._db.execute(stmt)
        if result.rowcount != 1:  # type: ignore[attr-defined]
            self._db.rollback()
            return False
        self._db.flush()
        return True

    def finalize_recovery(
        self,
        workflow_run_id: uuid.UUID,
        *,
        recovery_worker_id: str,
        new_status: WorkflowStatus,
        error_message: str | None = None,
        now: datetime | None = None,
    ) -> WorkflowStatus | None:
        """Atomically finalize a RECOVERING workflow, honoring live cancellation_requested."""
        current = now or datetime.now(timezone.utc)
        run = self.get_by_id(workflow_run_id)
        if run is None:
            return None

        effective_status = case(
            (
                WorkflowRun.cancellation_requested.is_(True),
                literal(WorkflowStatus.CANCELLED.name),
            ),
            else_=literal(new_status.name),
        )
        effective_completed_at = case(
            (
                or_(
                    WorkflowRun.cancellation_requested.is_(True),
                    literal(new_status in (WorkflowStatus.FAILED, WorkflowStatus.CANCELLED)),
                ),
                current,
            ),
            else_=None,
        )
        effective_errors = (
            case(
                (
                    WorkflowRun.cancellation_requested.is_(True),
                    literal(list(run.errors), type_=WorkflowRun.errors.type),
                ),
                else_=literal(
                    list(run.errors) + [error_message],
                    type_=WorkflowRun.errors.type,
                ),
            )
            if error_message
            else WorkflowRun.errors
        )
        stmt = (
            update(WorkflowRun)
            .where(
                WorkflowRun.id == workflow_run_id,
                WorkflowRun.status == WorkflowStatus.RECOVERING,
                WorkflowRun.worker_id == recovery_worker_id,
                WorkflowRun.lease_expires_at.is_not(None),
                WorkflowRun.lease_expires_at > current,
            )
            .values(
                status=effective_status,
                worker_id=None,
                lease_expires_at=None,
                heartbeat_at=None,
                errors=effective_errors,
                completed_at=effective_completed_at,
                updated_at=current,
            )
        )
        result = self._db.execute(stmt)
        if result.rowcount != 1:  # type: ignore[attr-defined]
            self._db.rollback()
            return None
        self._db.flush()
        self._db.refresh(run)
        return run.status

    def claim_pending_workflow(
        self,
        workflow_run_id: uuid.UUID,
        *,
        worker_id: str = "default-worker",
        lease_seconds: float = 60.0,
    ) -> WorkflowRun | None:
        """Atomically claim a PENDING workflow, assigning worker_id and an initial lease."""
        now = datetime.now(timezone.utc)
        lease_until = now + timedelta(seconds=lease_seconds)
        stmt = (
            update(WorkflowRun)
            .where(
                WorkflowRun.id == workflow_run_id,
                WorkflowRun.status == WorkflowStatus.PENDING,
                WorkflowRun.cancellation_requested.is_(False),
            )
            .values(
                status=WorkflowStatus.RUNNING,
                worker_id=worker_id,
                lease_expires_at=lease_until,
                heartbeat_at=now,
                started_at=func.coalesce(WorkflowRun.started_at, now),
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

    def renew_lease(
        self,
        workflow_run_id: uuid.UUID,
        *,
        worker_id: str,
        lease_seconds: float = 60.0,
    ) -> bool:
        """Renew lease and heartbeat only if this worker still owns an active lease."""
        now = datetime.now(timezone.utc)
        lease_until = now + timedelta(seconds=lease_seconds)
        stmt = (
            update(WorkflowRun)
            .where(
                WorkflowRun.id == workflow_run_id,
                WorkflowRun.status == WorkflowStatus.RUNNING,
                WorkflowRun.worker_id == worker_id,
                or_(
                    WorkflowRun.lease_expires_at.is_(None),
                    WorkflowRun.lease_expires_at > now,
                ),
            )
            .values(
                lease_expires_at=lease_until,
                heartbeat_at=now,
                updated_at=now,
            )
        )
        result = self._db.execute(stmt)
        if result.rowcount != 1:  # type: ignore[attr-defined]
            self._db.rollback()
            return False
        self._db.flush()
        return True

    def reclaim_expired_workflow(
        self,
        workflow_run_id: uuid.UUID,
        *,
        expected_worker_id: str | None,
        new_status: WorkflowStatus,
        error_message: str | None = None,
        now: datetime | None = None,
    ) -> bool:
        """Atomically reclaim an expired RUNNING workflow only if still abandoned."""
        current = now or datetime.now(timezone.utc)
        run = self.get_by_id(workflow_run_id)
        if run is None:
            return False

        errors = list(run.errors)
        if error_message:
            errors.append(error_message)

        completed_at = (
            current
            if new_status in (WorkflowStatus.FAILED, WorkflowStatus.CANCELLED)
            else None
        )
        worker_cond = (
            WorkflowRun.worker_id == expected_worker_id
            if expected_worker_id is not None
            else WorkflowRun.worker_id.is_(None)
        )
        stmt = (
            update(WorkflowRun)
            .where(
                WorkflowRun.id == workflow_run_id,
                WorkflowRun.status == WorkflowStatus.RUNNING,
                worker_cond,
                or_(
                    WorkflowRun.lease_expires_at.is_(None),
                    WorkflowRun.lease_expires_at <= current,
                ),
            )
            .values(
                status=new_status,
                worker_id=None,
                lease_expires_at=None,
                heartbeat_at=None,
                errors=errors,
                completed_at=completed_at,
                updated_at=current,
            )
        )
        result = self._db.execute(stmt)
        if result.rowcount != 1:  # type: ignore[attr-defined]
            self._db.rollback()
            return False
        self._db.flush()
        return True

    def complete_owned_workflow(
        self,
        workflow_run_id: uuid.UUID,
        *,
        worker_id: str,
        status: WorkflowStatus,
        current_stage: str | None,
        revision_count: int,
        clarification_request: dict[str, Any] | None,
        warnings: list[str],
        errors: list[str],
        output_summary: dict[str, Any],
        completed_at: datetime | None,
    ) -> bool:
        """Conditionally finalize a workflow only if worker owns an unexpired lease."""
        now = datetime.now(timezone.utc)
        stmt = (
            update(WorkflowRun)
            .where(
                WorkflowRun.id == workflow_run_id,
                WorkflowRun.status == WorkflowStatus.RUNNING,
                WorkflowRun.worker_id == worker_id,
                WorkflowRun.lease_expires_at.is_not(None),
                WorkflowRun.lease_expires_at > now,
            )
            .values(
                status=status,
                current_stage=current_stage,
                revision_count=revision_count,
                clarification_request=clarification_request,
                warnings=warnings,
                errors=errors,
                output_summary=output_summary,
                completed_at=completed_at,
                worker_id=None,
                lease_expires_at=None,
                heartbeat_at=None,
                updated_at=now,
            )
        )
        result = self._db.execute(stmt)
        if result.rowcount != 1:  # type: ignore[attr-defined]
            self._db.rollback()
            return False
        self._db.flush()
        return True

    def fail_owned_workflow(
        self,
        workflow_run_id: uuid.UUID,
        *,
        worker_id: str,
        error_message: str,
    ) -> bool:
        """Conditionally mark a workflow FAILED only if worker owns an unexpired lease."""
        now = datetime.now(timezone.utc)
        run = self.get_by_id(workflow_run_id)
        if run is None:
            return False
        errors = list(run.errors) + [error_message]
        stmt = (
            update(WorkflowRun)
            .where(
                WorkflowRun.id == workflow_run_id,
                WorkflowRun.status == WorkflowStatus.RUNNING,
                WorkflowRun.worker_id == worker_id,
                WorkflowRun.lease_expires_at.is_not(None),
                WorkflowRun.lease_expires_at > now,
            )
            .values(
                status=WorkflowStatus.FAILED,
                errors=errors,
                completed_at=now,
                worker_id=None,
                lease_expires_at=None,
                heartbeat_at=None,
                updated_at=now,
            )
        )
        result = self._db.execute(stmt)
        if result.rowcount != 1:  # type: ignore[attr-defined]
            self._db.rollback()
            return False
        self._db.flush()
        return True

    def _verify_and_touch_status_ownership(
        self,
        workflow_run_id: uuid.UUID,
        *,
        expected_status: WorkflowStatus,
        worker_id: str,
        lease_seconds: float | None = None,
    ) -> bool:
        """Atomically verify active lease ownership for a status and optionally extend it."""
        now = datetime.now(timezone.utc)
        values: dict[str, Any] = {"heartbeat_at": now, "updated_at": now}
        if lease_seconds is not None:
            values["lease_expires_at"] = now + timedelta(seconds=lease_seconds)

        stmt = (
            update(WorkflowRun)
            .where(
                WorkflowRun.id == workflow_run_id,
                WorkflowRun.status == expected_status,
                WorkflowRun.worker_id == worker_id,
                WorkflowRun.lease_expires_at.is_not(None),
                WorkflowRun.lease_expires_at > now,
            )
            .values(**values)
        )
        result = self._db.execute(stmt)
        if result.rowcount != 1:  # type: ignore[attr-defined]
            self._db.rollback()
            return False
        return True

    def verify_and_touch_ownership(
        self,
        workflow_run_id: uuid.UUID,
        *,
        worker_id: str,
        lease_seconds: float | None = None,
    ) -> bool:
        """Atomically verify active lease ownership and optionally extend lease_expires_at."""
        return self._verify_and_touch_status_ownership(
            workflow_run_id,
            expected_status=WorkflowStatus.RUNNING,
            worker_id=worker_id,
            lease_seconds=lease_seconds,
        )

    def verify_and_touch_recovery_ownership(
        self,
        workflow_run_id: uuid.UUID,
        *,
        recovery_worker_id: str,
        recovery_lease_seconds: float | None = None,
    ) -> bool:
        """Atomically verify active recovery lease ownership and optionally extend it."""
        return self._verify_and_touch_status_ownership(
            workflow_run_id,
            expected_status=WorkflowStatus.RECOVERING,
            worker_id=recovery_worker_id,
            lease_seconds=recovery_lease_seconds,
        )

    def add_agent_run_if_owned(
        self,
        *,
        workflow_run_id: uuid.UUID,
        worker_id: str,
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
    ) -> AgentRun | None:
        """Atomically verify lease ownership and record an AgentRun."""
        if not self.verify_and_touch_ownership(workflow_run_id, worker_id=worker_id):
            return None
        return self.add_agent_run(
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

    def add_event_if_owned(
        self,
        *,
        workflow_run_id: uuid.UUID,
        worker_id: str,
        event_type: str,
        message: str,
        stage: str | None = None,
        payload: dict[str, Any] | None = None,
    ) -> WorkflowEvent | None:
        """Atomically verify lease ownership and record a WorkflowEvent."""
        if not self.verify_and_touch_ownership(workflow_run_id, worker_id=worker_id):
            return None
        return self.add_event(
            workflow_run_id=workflow_run_id,
            event_type=event_type,
            message=message,
            stage=stage,
            payload=payload,
        )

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
