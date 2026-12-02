"""Durable background worker executing LangGraph dataset workflows with SQLite recovery."""

import asyncio
import uuid
from collections.abc import Callable
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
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
    """Durable async background worker backed by SQLite job claiming and checkpointing."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session] | None = None,
        settings: Settings | None = None,
        model_router_factory: Callable[[], ModelRouter] | None = None,
        checkpoint_db_path: Path | None = None,
        poll_interval_seconds: float = 0.2,
        enable_polling: bool = True,
    ) -> None:
        self._settings = settings or get_settings()
        self._session_factory = session_factory or get_session_factory()
        self._model_router_factory = model_router_factory or get_model_router
        self._checkpoint_db_path = (
            checkpoint_db_path
            if checkpoint_db_path is not None
            else self._settings.resolved_projects_dir / "adb_checkpoints.sqlite"
        )
        self._poll_interval = poll_interval_seconds
        self._enable_polling = enable_polling
        self._wake_event: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None
        self._running = False

    @property
    def is_running(self) -> bool:
        """Return True if the background consumer loop is active."""
        return self._running

    @property
    def checkpoint_db_path(self) -> Path:
        """Return path to the persistent LangGraph SQLite checkpoint database."""
        return self._checkpoint_db_path

    async def start(self) -> None:
        """Recover interrupted/pending workflows and start the DB polling loop."""
        if self._running:
            return
        self._checkpoint_db_path.parent.mkdir(parents=True, exist_ok=True)
        await self.recover_on_startup()
        self._wake_event = asyncio.Event()
        self._running = True
        if self._enable_polling:
            self._task = asyncio.create_task(self._consume_loop(), name="adb-workflow-worker")
        logger.info("WorkflowWorker started (checkpoint_db=%s)", self._checkpoint_db_path)

    async def stop(self) -> None:
        """Gracefully stop polling without discarding persisted pending workflows."""
        self._running = False
        if self._wake_event is not None:
            self._wake_event.set()
        if self._task is not None:
            self._task.cancel()
            with suppress(asyncio.CancelledError):
                await self._task
            self._task = None
        self._wake_event = None
        logger.info("WorkflowWorker stopped")

    def enqueue(self, workflow_run_id: uuid.UUID) -> bool:
        """Wake the polling loop to claim a persisted pending workflow."""
        with self._session_factory() as db:
            repo = WorkflowRepository(db)
            run = repo.get_by_id(workflow_run_id)
            if run is None or run.status != WorkflowStatus.PENDING:
                return False
        if self._wake_event is not None:
            self._wake_event.set()
        return True

    async def recover_on_startup(self) -> None:
        """Inspect interrupted RUNNING workflows and recover from checkpoints or fail safely."""
        self._checkpoint_db_path.parent.mkdir(parents=True, exist_ok=True)
        async with AsyncSqliteSaver.from_conn_string(str(self._checkpoint_db_path)) as checkpointer:
            with self._session_factory() as db:
                repo = WorkflowRepository(db)
                interrupted = repo.list_interrupted_running()
                for run in interrupted:
                    if run.cancellation_requested:
                        repo.update_workflow_run(
                            run,
                            status=WorkflowStatus.CANCELLED,
                            completed_at=datetime.now(timezone.utc),
                        )
                        repo.add_event(
                            workflow_run_id=run.id,
                            event_type="status_changed",
                            stage=run.current_stage,
                            message="Interrupted workflow cancelled on startup recovery",
                        )
                        continue

                    config = {"configurable": {"thread_id": str(run.id)}}
                    ckpt = await checkpointer.aget_tuple(config)  # type: ignore[arg-type]
                    if ckpt is not None:
                        repo.update_workflow_run(run, status=WorkflowStatus.PENDING)
                        repo.add_event(
                            workflow_run_id=run.id,
                            event_type="recovery_queued",
                            stage=run.current_stage,
                            message=(
                                "Interrupted running workflow recovered from checkpoint "
                                "and re-queued as pending"
                            ),
                        )
                    else:
                        repo.update_workflow_run(
                            run,
                            status=WorkflowStatus.FAILED,
                            errors=list(run.errors)
                            + ["Workflow interrupted before a persistent checkpoint was saved"],
                            completed_at=datetime.now(timezone.utc),
                        )
                        repo.add_event(
                            workflow_run_id=run.id,
                            event_type="error",
                            stage=run.current_stage,
                            message="Interrupted workflow marked failed: no recoverable checkpoint",
                        )

                pending_count = len(repo.list_pending(limit=100))
                db.commit()
                if interrupted or pending_count:
                    logger.info(
                        "Startup recovery complete: interrupted=%d pending=%d",
                        len(interrupted),
                        pending_count,
                    )

    def claim_next_pending(self) -> uuid.UUID | None:
        """Atomically claim the next persisted PENDING workflow in SQLite."""
        with self._session_factory() as db:
            repo = WorkflowRepository(db)
            candidates = repo.list_pending(limit=5)
            for candidate in candidates:
                claimed = repo.claim_pending_workflow(candidate.id)
                if claimed is not None:
                    repo.add_event(
                        workflow_run_id=claimed.id,
                        event_type="status_changed",
                        message="Workflow claimed and execution started",
                    )
                    db.commit()
                    return claimed.id
        return None

    async def _consume_loop(self) -> None:
        while self._running:
            claimed_id = self.claim_next_pending()
            if claimed_id is not None:
                try:
                    await self.execute_workflow_run(claimed_id, already_claimed=True)
                except Exception:
                    logger.exception("Unhandled worker error for workflow_run_id=%s", claimed_id)
                continue

            if self._wake_event is None:
                break
            self._wake_event.clear()
            with suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake_event.wait(), timeout=self._poll_interval)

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

    async def execute_workflow_run(
        self,
        workflow_run_id: uuid.UUID,
        *,
        already_claimed: bool = False,
    ) -> None:
        """Execute or resume a persisted WorkflowRun using AsyncSqliteSaver checkpoints."""
        with self._session_factory() as db:
            repo = WorkflowRepository(db)
            run = repo.get_by_id(workflow_run_id)
            if run is None:
                logger.warning("WorkflowRun %s not found", workflow_run_id)
                return

            if not already_claimed:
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
                claimed = repo.claim_pending_workflow(workflow_run_id)
                if claimed is None:
                    return
                repo.add_event(
                    workflow_run_id=claimed.id,
                    event_type="status_changed",
                    message="Workflow execution started",
                )
                db.commit()
                run = claimed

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
            human_decision = run.human_decision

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

        self._checkpoint_db_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            context = self._build_context()
            async with AsyncSqliteSaver.from_conn_string(
                str(self._checkpoint_db_path)
            ) as checkpointer:
                graph = build_dataset_workflow_graph(
                    context=context,
                    on_agent_result=_on_agent_result,
                    on_transition=_on_transition,
                    check_cancel=_check_cancel,
                    checkpointer=checkpointer,
                )
                config: dict[str, Any] = {"configurable": {"thread_id": str(workflow_run_id)}}
                snapshot = await graph.aget_state(config)  # type: ignore[arg-type]

                if snapshot.values:
                    # Preserve prior checkpointed state (research, records, plan, etc.)
                    if snapshot.next:
                        if human_decision is not None:
                            await graph.aupdate_state(
                                config,  # type: ignore[arg-type]
                                {
                                    "human_decision": human_decision,
                                    "clarification_request": None,
                                    "status": "running",
                                },
                            )
                        final_state = await graph.ainvoke(None, config=config)  # type: ignore[arg-type]
                    else:
                        merged = dict(snapshot.values)
                        merged["human_decision"] = human_decision
                        merged["clarification_request"] = None
                        merged["status"] = "running"
                        merged["resume_from_stage"] = initial_state.get("resume_from_stage")
                        final_state = await graph.ainvoke(merged, config=config)  # type: ignore[arg-type]
                else:
                    final_state = await graph.ainvoke(initial_state, config=config)  # type: ignore[arg-type]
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
