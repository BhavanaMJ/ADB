"""REST API endpoints for agents, templates, schemas, and workflow orchestration."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.agents import AgentDescriptor, list_agent_descriptors
from app.auth.dependencies import (
    ALL_PROJECT_ROLES,
    CONTRIBUTE_ROLES,
    get_current_user,
    require_project_role,
)
from app.core.config import Settings, get_settings
from app.database.models.auth import User
from app.database.session import get_db
from app.registries import (
    DatasetSchemaDefinition,
    DatasetTemplateMetadata,
    SchemaRegistry,
    TemplateRegistry,
)
from app.services.project_service import ProjectNotFoundError, SpecificationNotFoundError
from app.services.workflow_service import (
    AgentRunResponse,
    DuplicateWorkflowError,
    InvalidWorkflowTransitionError,
    WorkflowDecisionRequest,
    WorkflowNotFoundError,
    WorkflowRunDetailResponse,
    WorkflowRunResponse,
    WorkflowService,
    WorkflowStartRequest,
)
from worker import WorkflowWorker, get_workflow_worker

router = APIRouter(tags=["workflows"])


def get_workflow_service(
    db: Session = Depends(get_db),
    worker: WorkflowWorker = Depends(get_workflow_worker),
) -> WorkflowService:
    """FastAPI dependency constructing WorkflowService."""
    return WorkflowService(db=db, worker=worker)


@router.get(
    "/agents",
    response_model=list[AgentDescriptor],
    summary="List registered agents and capabilities",
)
def list_agents(_actor: User = Depends(get_current_user)) -> list[AgentDescriptor]:
    """Return descriptors for all eight canonical ADB agents."""
    return list_agent_descriptors()


@router.get(
    "/templates",
    response_model=list[DatasetTemplateMetadata],
    summary="List available dataset templates",
)
def list_templates(
    _actor: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> list[DatasetTemplateMetadata]:
    """Discover and return all dataset templates from dataset_templates/."""
    schema_reg = SchemaRegistry(settings.resolved_schemas_dir)
    template_reg = TemplateRegistry(settings.resolved_templates_dir, schema_reg)
    return template_reg.list_templates()


@router.get(
    "/schemas",
    response_model=list[DatasetSchemaDefinition],
    summary="List registered dataset schemas and versions",
)
def list_schemas(
    _actor: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> list[DatasetSchemaDefinition]:
    """Discover and return all registered dataset schemas from schemas/."""
    schema_reg = SchemaRegistry(settings.resolved_schemas_dir)
    return schema_reg.list_schemas()


@router.post(
    "/projects/{project_id}/workflows",
    response_model=WorkflowRunResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Start a dataset workflow for a project specification",
)
def start_project_workflow(
    project_id: uuid.UUID,
    payload: WorkflowStartRequest,
    _actor: User = Depends(require_project_role(CONTRIBUTE_ROLES)),
    service: WorkflowService = Depends(get_workflow_service),
) -> WorkflowRunResponse:
    """Enqueue a LangGraph dataset workflow for background execution."""
    try:
        return service.start_workflow(project_id, payload)
    except (ProjectNotFoundError, SpecificationNotFoundError) as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except DuplicateWorkflowError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.get(
    "/projects/{project_id}/workflows",
    response_model=list[WorkflowRunResponse],
    summary="List workflow runs for a project",
)
def list_project_workflows(
    project_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: WorkflowService = Depends(get_workflow_service),
) -> list[WorkflowRunResponse]:
    """List all workflow runs belonging to a project."""
    try:
        return service.list_project_workflows(project_id)
    except ProjectNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get(
    "/workflows/{workflow_run_id}",
    response_model=WorkflowRunDetailResponse,
    summary="Get workflow status, agent runs, and events",
)
def get_workflow(
    workflow_run_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: WorkflowService = Depends(get_workflow_service),
) -> WorkflowRunDetailResponse:
    """Retrieve full execution details for a workflow run."""
    try:
        return service.get_workflow_detail(workflow_run_id)
    except WorkflowNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.get(
    "/workflows/{workflow_run_id}/agents",
    response_model=list[AgentRunResponse],
    summary="List agent executions for a workflow run",
)
def get_workflow_agents(
    workflow_run_id: uuid.UUID,
    _actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    service: WorkflowService = Depends(get_workflow_service),
) -> list[AgentRunResponse]:
    """Retrieve per-agent execution records for a workflow run."""
    try:
        return service.list_agent_runs(workflow_run_id)
    except WorkflowNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post(
    "/workflows/{workflow_run_id}/cancel",
    response_model=WorkflowRunResponse,
    summary="Request cancellation of an active workflow",
)
def cancel_workflow(
    workflow_run_id: uuid.UUID,
    _actor: User = Depends(require_project_role(CONTRIBUTE_ROLES)),
    service: WorkflowService = Depends(get_workflow_service),
) -> WorkflowRunResponse:
    """Request workflow cancellation."""
    try:
        return service.cancel_workflow(workflow_run_id)
    except WorkflowNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidWorkflowTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.post(
    "/workflows/{workflow_run_id}/decision",
    response_model=WorkflowRunResponse,
    summary="Supply clarification or human decision for a waiting workflow",
)
def supply_workflow_decision(
    workflow_run_id: uuid.UUID,
    payload: WorkflowDecisionRequest,
    _actor: User = Depends(require_project_role(CONTRIBUTE_ROLES)),
    service: WorkflowService = Depends(get_workflow_service),
) -> WorkflowRunResponse:
    """Resume a workflow paused in waiting_for_input status."""
    try:
        return service.supply_decision(workflow_run_id, payload)
    except WorkflowNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except InvalidWorkflowTransitionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
