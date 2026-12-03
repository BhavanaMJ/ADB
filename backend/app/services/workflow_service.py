"""Service layer for workflow orchestration, cancellation, and human decisions."""

import uuid
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.acquisition.models import AcquisitionStatus
from app.agents import AgentName
from app.database.models import AgentRun, WorkflowEvent, WorkflowRun, WorkflowStatus
from app.database.repositories import (
    DatasetSpecRepository,
    ProjectRepository,
    WorkflowRepository,
)
from app.database.repositories.acquisition_repository import AcquisitionRepository
from worker import WorkflowWorker


class WorkflowNotFoundError(Exception):
    """Raised when a WorkflowRun UUID does not exist."""


class DuplicateWorkflowError(Exception):
    """Raised when an active workflow already exists for a specification."""


class InvalidWorkflowTransitionError(Exception):
    """Raised when a workflow action is invalid in its current state."""


class WorkflowStartRequest(BaseModel):
    """Request payload to start a dataset workflow for a specification."""

    specification_id: uuid.UUID
    max_revisions: int = Field(default=2, ge=0, le=5)
    enable_targeted_regeneration: bool = Field(default=False)
    acquired_source_item_ids: list[uuid.UUID] = Field(default_factory=list)


class WorkflowDecisionRequest(BaseModel):
    """Human clarification or approval decision payload."""

    decision: dict[str, Any] = Field(default_factory=dict)
    resume_from_stage: str | None = None


class AgentRunResponse(BaseModel):
    """Serialized AgentRun execution details."""

    id: uuid.UUID
    workflow_run_id: uuid.UUID
    agent_name: str
    stage_order: int
    attempt: int
    status: str
    input_summary: dict[str, Any]
    output_summary: dict[str, Any]
    warnings: list[str]
    errors: list[str]
    model_provider: str | None
    model_name: str | None
    prompt_version: str | None
    usage_metadata: dict[str, Any]
    duration_ms: float
    started_at: datetime | None
    completed_at: datetime | None


class WorkflowEventResponse(BaseModel):
    """Serialized WorkflowEvent."""

    id: uuid.UUID
    event_type: str
    stage: str | None
    message: str
    payload: dict[str, Any]
    created_at: datetime


class WorkflowRunResponse(BaseModel):
    """Serialized WorkflowRun summary."""

    id: uuid.UUID
    project_id: uuid.UUID
    specification_id: uuid.UUID
    status: WorkflowStatus
    current_stage: str | None
    revision_count: int
    max_revisions: int
    enable_targeted_regeneration: bool = False
    cancellation_requested: bool
    clarification_request: dict[str, Any] | None
    warnings: list[str]
    errors: list[str]
    output_summary: dict[str, Any]
    acquired_source_item_ids: list[str] = Field(default_factory=list)
    started_at: datetime | None
    completed_at: datetime | None
    created_at: datetime
    updated_at: datetime


class WorkflowRunDetailResponse(WorkflowRunResponse):
    """Detailed WorkflowRun including agent runs and transition events."""

    agent_runs: list[AgentRunResponse] = Field(default_factory=list)
    events: list[WorkflowEventResponse] = Field(default_factory=list)


def _to_run_response(run: WorkflowRun) -> WorkflowRunResponse:
    return WorkflowRunResponse(
        id=run.id,
        project_id=run.project_id,
        specification_id=run.specification_id,
        status=run.status,
        current_stage=run.current_stage,
        revision_count=run.revision_count,
        max_revisions=run.max_revisions,
        enable_targeted_regeneration=bool(run.enable_targeted_regeneration),
        cancellation_requested=run.cancellation_requested,
        clarification_request=run.clarification_request,
        warnings=run.warnings,
        errors=run.errors,
        output_summary=run.output_summary,
        acquired_source_item_ids=list(run.acquired_source_item_ids or []),
        started_at=run.started_at,
        completed_at=run.completed_at,
        created_at=run.created_at,
        updated_at=run.updated_at,
    )


def _to_agent_run_response(record: AgentRun) -> AgentRunResponse:
    return AgentRunResponse(
        id=record.id,
        workflow_run_id=record.workflow_run_id,
        agent_name=record.agent_name,
        stage_order=record.stage_order,
        attempt=record.attempt,
        status=record.status,
        input_summary=record.input_summary,
        output_summary=record.output_summary,
        warnings=record.warnings,
        errors=record.errors,
        model_provider=record.model_provider,
        model_name=record.model_name,
        prompt_version=record.prompt_version,
        usage_metadata=record.usage_metadata,
        duration_ms=record.duration_ms,
        started_at=record.started_at,
        completed_at=record.completed_at,
    )


def _to_event_response(event: WorkflowEvent) -> WorkflowEventResponse:
    return WorkflowEventResponse(
        id=event.id,
        event_type=event.event_type,
        stage=event.stage,
        message=event.message,
        payload=event.payload,
        created_at=event.created_at,
    )


class WorkflowService:
    """Coordinates workflow lifecycle APIs with DB persistence and background worker."""

    def __init__(self, db: Session, worker: WorkflowWorker) -> None:
        self._db = db
        self._worker = worker
        self._projects = ProjectRepository(db)
        self._specs = DatasetSpecRepository(db)
        self._workflows = WorkflowRepository(db)
        self._acquisitions = AcquisitionRepository(db)

    def start_workflow(
        self,
        project_id: uuid.UUID,
        payload: WorkflowStartRequest,
    ) -> WorkflowRunResponse:
        """Validate ownership, prevent duplicates, persist WorkflowRun, and enqueue."""
        from app.services.project_service import ProjectNotFoundError, SpecificationNotFoundError

        if self._projects.get_by_id(project_id) is None:
            raise ProjectNotFoundError(f"Project {project_id} not found")

        spec = self._specs.get_by_id(payload.specification_id, project_id=project_id)
        if spec is None:
            raise SpecificationNotFoundError(
                f"Specification {payload.specification_id} not found for project {project_id}"
            )

        active = self._workflows.get_active_for_spec(
            project_id=project_id,
            specification_id=payload.specification_id,
        )
        if active is not None:
            raise DuplicateWorkflowError(
                f"An active workflow ({active.id}) already exists for specification {spec.id}"
            )

        # Validate explicitly selected acquired source items (must belong to project,
        # have status="acquired", provenance metadata, storage path, and checksum).
        validated_item_ids: list[str] = []
        seen_item_ids: set[uuid.UUID] = set()
        for item_id in payload.acquired_source_item_ids:
            if item_id in seen_item_ids:
                continue
            seen_item_ids.add(item_id)
            item = self._acquisitions.get_item(item_id)
            if item is None or item.project_id != project_id:
                raise InvalidWorkflowTransitionError(
                    f"Acquired source item {item_id} not found for project {project_id}."
                )
            if item.acquisition_status != AcquisitionStatus.ACQUIRED.value:
                raise InvalidWorkflowTransitionError(
                    f"Source item {item_id} has status {item.acquisition_status!r}; "
                    "only 'acquired' items can be attached to a workflow."
                )
            if (
                not item.provenance_metadata
                or not item.relative_storage_path
                or not item.file_checksum
            ):
                raise InvalidWorkflowTransitionError(
                    f"Source item {item_id} lacks complete provenance, storage path, or checksum."
                )
            validated_item_ids.append(str(item.id))

        run = self._workflows.create_workflow_run(
            project_id=project_id,
            specification_id=payload.specification_id,
            max_revisions=payload.max_revisions,
            enable_targeted_regeneration=bool(payload.enable_targeted_regeneration),
            acquired_source_item_ids=validated_item_ids,
        )
        self._workflows.add_event(
            workflow_run_id=run.id,
            event_type="status_changed",
            message="Workflow enqueued",
            payload={"enable_targeted_regeneration": bool(run.enable_targeted_regeneration)},
        )
        self._db.commit()
        self._worker.enqueue(run.id)
        return _to_run_response(run)

    def list_project_workflows(self, project_id: uuid.UUID) -> list[WorkflowRunResponse]:
        """List all workflow runs for a project."""
        from app.services.project_service import ProjectNotFoundError

        if self._projects.get_by_id(project_id) is None:
            raise ProjectNotFoundError(f"Project {project_id} not found")
        runs = self._workflows.list_by_project(project_id)
        return [_to_run_response(r) for r in runs]

    def get_workflow_detail(self, workflow_run_id: uuid.UUID) -> WorkflowRunDetailResponse:
        """Return full workflow run state, agent runs, and events."""
        run = self._workflows.get_by_id(workflow_run_id)
        if run is None:
            raise WorkflowNotFoundError(f"WorkflowRun {workflow_run_id} not found")
        agent_runs = self._workflows.list_agent_runs(workflow_run_id)
        events = self._workflows.list_events(workflow_run_id)
        base = _to_run_response(run)
        return WorkflowRunDetailResponse(
            **base.model_dump(),
            agent_runs=[_to_agent_run_response(a) for a in agent_runs],
            events=[_to_event_response(e) for e in events],
        )

    def list_agent_runs(self, workflow_run_id: uuid.UUID) -> list[AgentRunResponse]:
        """List agent execution records for a workflow run."""
        if self._workflows.get_by_id(workflow_run_id) is None:
            raise WorkflowNotFoundError(f"WorkflowRun {workflow_run_id} not found")
        return [_to_agent_run_response(a) for a in self._workflows.list_agent_runs(workflow_run_id)]

    def cancel_workflow(self, workflow_run_id: uuid.UUID) -> WorkflowRunResponse:
        """Request cancellation of a pending, running, or waiting workflow."""
        run = self._workflows.get_by_id(workflow_run_id)
        if run is None:
            raise WorkflowNotFoundError(f"WorkflowRun {workflow_run_id} not found")

        if run.status in (
            WorkflowStatus.COMPLETED,
            WorkflowStatus.COMPLETED_WITH_WARNINGS,
            WorkflowStatus.FAILED,
            WorkflowStatus.CANCELLED,
        ):
            raise InvalidWorkflowTransitionError(
                f"Cannot cancel workflow in terminal status {run.status.value!r}"
            )

        new_status = (
            WorkflowStatus.CANCELLED
            if run.status in (WorkflowStatus.PENDING, WorkflowStatus.WAITING_FOR_INPUT)
            else run.status
        )
        completed_at = (
            datetime.now(timezone.utc) if new_status == WorkflowStatus.CANCELLED else None
        )
        updated = self._workflows.update_workflow_run(
            run,
            status=new_status,
            cancellation_requested=True,
            completed_at=completed_at,
        )
        self._workflows.add_event(
            workflow_run_id=run.id,
            event_type="cancellation_requested",
            stage=run.current_stage,
            message="Cancellation requested by user",
        )
        self._db.commit()
        return _to_run_response(updated)

    def supply_decision(
        self,
        workflow_run_id: uuid.UUID,
        payload: WorkflowDecisionRequest,
    ) -> WorkflowRunResponse:
        """Supply clarification or human decision for a waiting workflow and re-enqueue."""
        run = self._workflows.get_by_id(workflow_run_id)
        if run is None:
            raise WorkflowNotFoundError(f"WorkflowRun {workflow_run_id} not found")

        if run.status != WorkflowStatus.WAITING_FOR_INPUT:
            raise InvalidWorkflowTransitionError(
                f"Workflow {workflow_run_id} is not waiting for input "
                f"(status={run.status.value!r})"
            )

        if not payload.decision:
            raise InvalidWorkflowTransitionError("Decision payload cannot be empty")

        allowed_stages = {name.value for name in AgentName}
        if (
            payload.resume_from_stage is not None
            and payload.resume_from_stage not in allowed_stages
        ):
            raise InvalidWorkflowTransitionError(
                f"Invalid resume_from_stage: {payload.resume_from_stage!r}"
            )

        decision_data = dict(payload.decision)
        if payload.resume_from_stage:
            decision_data["resume_from_stage"] = payload.resume_from_stage

        updated = self._workflows.update_workflow_run(
            run,
            status=WorkflowStatus.PENDING,
            human_decision=decision_data,
            clear_clarification=True,
        )
        self._workflows.add_event(
            workflow_run_id=run.id,
            event_type="human_decision_received",
            stage=run.current_stage,
            message="Human decision supplied; workflow re-enqueued",
            payload=decision_data,
        )
        self._db.commit()
        self._worker.enqueue(run.id)
        return _to_run_response(updated)
