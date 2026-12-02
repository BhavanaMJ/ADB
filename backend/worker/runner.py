"""Background worker executing LangGraph dataset workflows asynchronously."""

import asyncio
import uuid
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timezone
from typing import Any

from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy.orm import Session, sessionmaker

from app.agents import AgentExecutionContext, AgentResult
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.database.models import DatasetSpecification, Project, WorkflowStatus
from app.database.repositories import WorkflowRepository
from app.database.session import get_session_factory
from app.llm import ModelRouter, get_model_router
from app.registries import PromptRegistry, SchemaRegistry, TemplateRegistry
from app.storage import LocalStorage, StorageService
from app.workflows import WorkflowGraphState, build_dataset_workflow_graph

logger = get_logger(__name__)


class WorkflowWorker:
    """In-process async background worker for executing persisted workflow runs."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session] | None = None,
        settings: Settings | None = None,
        model_router_factory: Callable[[], ModelRouter] | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        self._session_factory = session_factory or get_session_factory()
        self._model_router_factory = model_router_factory or get_model_router
        self._queue: asyncio.Queue[uuid.UUID] | None = None
        self._active_ids: set[uuid.UUID] = set()
        self._task: asyncio.Task[None] | None = None
        self._running = False
        self._checkpointer = MemorySaver()

    @property
    def is_running(self) -> bool:
        """Return True if the background consumer loop is active."""
        return self._running

    @property
    def active_job_ids(self) -> set[uuid.UUID]:
        """Return currently queued or executing workflow run IDs."""
        return set(self._active_ids)

    async def start(self) -> None:
        """Start the background worker consumer task."""
        if self._running:
            return
        self._queue = asyncio.Queue()
        self._running = True
        self._task = asyncio.create_task(self._consume_loop(), name="adb-workflow-worker")
        logger.info("WorkflowWorker started")

    async def stop(self) -> None:
        """Gracefully stop the background worker consumer task."""
        self._running = False
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._queue = None
        logger.info("WorkflowWorker stopped")

    def enqueue(self, workflow_run_id: uuid.UUID) -> bool:
        """Enqueue a workflow run if not already queued or executing."""
        if workflow_run_id in self._active_ids:
            return False
        self._active_ids.add(workflow_run_id)
        if self._queue is not None:
            self._queue.put_nowait(workflow_run_id)
        return True

    async def _consume_loop(self) -> None:
        while self._running and self._queue is not None:
            try:
                workflow_run_id = await asyncio.wait_for(self._queue.get(), timeout=0.5)
            except asyncio.TimeoutError:
                continue
            try:
                await self.execute_workflow_run(workflow_run_id)
            except Exception:
                logger.exception("Unhandled worker error for workflow_run_id=%s", workflow_run_id)
            finally:
                self._active_ids.discard(workflow_run_id)
                if self._queue is not None:
                    self._queue.task_done()

    def _build_context(self) -> AgentExecutionContext:
        schema_registry = SchemaRegistry(self._settings.resolved_schemas_dir)
        template_registry = TemplateRegistry(
            self._settings.resolved_templates_dir,
            schema_registry,
        )
        prompt_registry = PromptRegistry(self._settings.resolved_prompts_dir)
        storage_service = StorageService(LocalStorage(self._settings.resolved_projects_dir))
        return AgentExecutionContext(
            model_router=self._model_router_factory(),
            prompt_registry=prompt_registry,
            schema_registry=schema_registry,
            template_registry=template_registry,
            storage_service=storage_service,
        )

    async def execute_workflow_run(self, workflow_run_id: uuid.UUID) -> None:
        """Execute or resume a persisted WorkflowRun via LangGraph."""
        with self._session_factory() as db:
            repo = WorkflowRepository(db)
            run = repo.get_by_id(workflow_run_id)
            if run is None:
                logger.warning("WorkflowRun %s not found", workflow_run_id)
                return
            if run.status in (
                WorkflowStatus.COMPLETED,
                WorkflowStatus.COMPLETED_WITH_WARNINGS,
                WorkflowStatus.CANCELLED,
                WorkflowStatus.FAILED,
            ):
                return
            if run.cancellation_requested:
                repo.update_workflow_run(
                    run,
                    status=WorkflowStatus.CANCELLED,
                    completed_at=datetime.now(timezone.utc),
                )
                repo.add_event(
                    workflow_run_id=run.id,
                    event_type="status_changed",
                    message="Workflow cancelled prior to execution",
                )
                db.commit()
                return

            project = db.get(Project, run.project_id)
            spec = db.get(DatasetSpecification, run.specification_id)
            if project is None or spec is None:
                repo.update_workflow_run(
                    run,
                    status=WorkflowStatus.FAILED,
                    errors=["Associated project or specification no longer exists"],
                    completed_at=datetime.now(timezone.utc),
                )
                db.commit()
                return

            repo.update_workflow_run(
                run,
                status=WorkflowStatus.RUNNING,
                started_at=run.started_at or datetime.now(timezone.utc),
                clear_clarification=True,
            )
            repo.add_event(
                workflow_run_id=run.id,
                event_type="status_changed",
                message="Workflow execution started",
            )
            db.commit()

            initial_state: WorkflowGraphState = {
                "workflow_run_id": str(run.id),
                "project_id": str(project.id),
                "project_slug": project.slug,
                "project_name": project.name,
                "specification_id": str(spec.id),
                "dataset_name": spec.dataset_name,
                "dataset_type": spec.dataset_type,
                "description": spec.description,
                "target_size": spec.target_size,
                "schema_id": str(
                    spec.schema_definition.get("schema_id") or spec.dataset_type
                ),
                "schema_version": str(spec.schema_definition.get("version") or "v1"),
                "template_id": spec.generation_configuration.get("template_id"),
                "configured_sources": list(
                    spec.generation_configuration.get("configured_sources") or []
                ),
                "batch_size": int(spec.generation_configuration.get("batch_size") or 5),
                "status": "running",
                "current_stage": run.current_stage,
                "revision_count": run.revision_count,
                "max_revisions": run.max_revisions,
                "max_retries": 1,
                "cancellation_requested": False,
                "human_decision": run.human_decision,
                "warnings": list(run.warnings),
                "errors": list(run.errors),
                "transitions": [],
                "resume_from_stage": (
                    run.human_decision.get("resume_from_stage")
                    if isinstance(run.human_decision, dict)
                    else None
                ),
            }

        def _on_agent_result(
            result: AgentResult[Any],
            stage_order: int,
            attempt: int,
        ) -> None:
            with self._session_factory() as cb_db:
                cb_repo = WorkflowRepository(cb_db)
                output_summary: dict[str, Any] = {}
                if result.output is not None:
                    dumped = result.output.model_dump()
                    # Avoid storing full candidate record lists inside SQLite rows.
                    dumped.pop("records", None)
                    dumped.pop("curated_records", None)
                    dumped.pop("findings", None)
                    output_summary = dumped

                cb_repo.add_agent_run(
                    workflow_run_id=workflow_run_id,
                    agent_name=result.agent_name.value,
                    stage_order=stage_order,
                    attempt=attempt,
                    status=result.status.value,
                    input_summary=result.input_summary,
                    output_summary=output_summary,
                    warnings=result.warnings,
                    errors=result.errors,
                    model_provider=result.model_provider,
                    model_name=result.model_name,
                    prompt_version=result.prompt_version,
                    usage_metadata=result.usage_metadata,
                    duration_ms=result.duration_ms,
                    started_at=result.started_at,
                    completed_at=result.completed_at,
                )
                cb_db.commit()

        def _on_transition(from_stage: str, to_stage: str, reason: str) -> None:
            with self._session_factory() as cb_db:
                cb_repo = WorkflowRepository(cb_db)
                cb_repo.add_event(
                    workflow_run_id=workflow_run_id,
                    event_type="transition",
                    stage=from_stage,
                    message=f"{from_stage} -> {to_stage} ({reason})",
                    payload={"from": from_stage, "to": to_stage, "reason": reason},
                )
                cb_db.commit()

        def _check_cancel() -> bool:
            with self._session_factory() as cb_db:
                cb_repo = WorkflowRepository(cb_db)
                latest = cb_repo.get_by_id(workflow_run_id)
                return bool(latest is not None and latest.cancellation_requested)

        try:
            context = self._build_context()
            graph = build_dataset_workflow_graph(
                context=context,
                on_agent_result=_on_agent_result,
                on_transition=_on_transition,
                check_cancel=_check_cancel,
                checkpointer=self._checkpointer,
            )
            final_state = await graph.ainvoke(
                initial_state,
                config={"configurable": {"thread_id": str(workflow_run_id)}},
            )
        except Exception as exc:
            logger.exception("Workflow execution error id=%s", workflow_run_id)
            with self._session_factory() as err_db:
                err_repo = WorkflowRepository(err_db)
                err_run = err_repo.get_by_id(workflow_run_id)
                if err_run is not None:
                    err_repo.update_workflow_run(
                        err_run,
                        status=WorkflowStatus.FAILED,
                        errors=list(err_run.errors) + [str(exc)],
                        completed_at=datetime.now(timezone.utc),
                    )
                    err_repo.add_event(
                        workflow_run_id=workflow_run_id,
                        event_type="error",
                        message=f"Worker exception: {exc}",
                    )
                    err_db.commit()
            return

        status_str = str(final_state.get("status") or "failed")
        mapped_status = WorkflowStatus(status_str)
        is_terminal = mapped_status in (
            WorkflowStatus.COMPLETED,
            WorkflowStatus.COMPLETED_WITH_WARNINGS,
            WorkflowStatus.FAILED,
            WorkflowStatus.CANCELLED,
        )

        with self._session_factory() as fin_db:
            fin_repo = WorkflowRepository(fin_db)
            fin_run = fin_repo.get_by_id(workflow_run_id)
            if fin_run is not None:
                fin_repo.update_workflow_run(
                    fin_run,
                    status=mapped_status,
                    current_stage=final_state.get("current_stage"),
                    revision_count=int(final_state.get("revision_count") or 0),
                    clarification_request=final_state.get("clarification_request"),
                    warnings=list(final_state.get("warnings") or []),
                    errors=list(final_state.get("errors") or []),
                    output_summary={
                        "schema_id": final_state.get("schema_id"),
                        "schema_version": final_state.get("schema_version"),
                        "curated_count": len(final_state.get("curated_records") or []),
                        "export_result": final_state.get("export_result"),
                        "benchmark_result": final_state.get("benchmark_result"),
                    },
                    completed_at=datetime.now(timezone.utc) if is_terminal else None,
                )
                fin_repo.add_event(
                    workflow_run_id=workflow_run_id,
                    event_type="status_changed",
                    stage=final_state.get("current_stage"),
                    message=f"Workflow reached status={mapped_status.value}",
                )
                fin_db.commit()


_worker_singleton: WorkflowWorker | None = None


def get_workflow_worker() -> WorkflowWorker:
    """Return process-wide WorkflowWorker singleton."""
    global _worker_singleton
    if _worker_singleton is None:
        _worker_singleton = WorkflowWorker()
    return _worker_singleton
