"""Durable background worker with atomic SQLite checkpoint fencing and lease recovery."""

import asyncio
import hashlib
import json
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import suppress
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    WRITES_IDX_MAP,
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
    get_checkpoint_metadata,
)
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from sqlalchemy.orm import Session, sessionmaker

from app.acquisition.models import AcquisitionStatus
from app.agents import AgentExecutionContext, AgentResult
from app.core.config import Settings, get_settings
from app.core.logging import get_logger
from app.database.models import DatasetSpecification, Project, WorkflowStatus
from app.database.repositories import WorkflowRepository
from app.database.repositories.acquisition_repository import AcquisitionRepository
from app.database.session import get_session_factory
from app.llm import ModelRouter, get_model_router
from app.registries import PromptRegistry, SchemaRegistry, TemplateRegistry
from app.services.artifact_service import ArtifactService
from app.storage import build_storage_service
from app.workflows import WorkflowGraphState, build_dataset_workflow_graph

logger = get_logger(__name__)

FENCE_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS workflow_fences (
    thread_id TEXT PRIMARY KEY,
    generation INTEGER NOT NULL
)
"""


class LeaseLostError(Exception):
    """Raised when a worker loses lease ownership or fencing generation."""


async def ensure_fence_table(saver: AsyncSqliteSaver) -> None:
    """Ensure the workflow_fences table exists in the checkpoint SQLite database."""
    await saver.setup()
    async with saver.lock:
        await saver.conn.execute("PRAGMA busy_timeout = 5000")
        await saver.conn.execute(FENCE_TABLE_SQL)
        await saver.conn.commit()


async def get_fencing_generation(saver: AsyncSqliteSaver, thread_id: str) -> int | None:
    """Read the current fencing generation for a workflow thread, or None if unset."""
    await ensure_fence_table(saver)
    async with saver.lock:
        cursor = await saver.conn.execute(
            "SELECT generation FROM workflow_fences WHERE thread_id = ?",
            (thread_id,),
        )
        row = await cursor.fetchone()
    return int(row[0]) if row is not None else None


async def compare_and_advance_fencing_generation(
    saver: AsyncSqliteSaver,
    thread_id: str,
    *,
    expected_generation: int | None,
) -> int:
    """Atomically advance generation only if it still equals expected_generation."""
    await ensure_fence_table(saver)
    async with saver.lock:
        await saver.conn.execute("BEGIN IMMEDIATE")
        try:
            if expected_generation is None:
                cursor = await saver.conn.execute(
                    """
                    INSERT INTO workflow_fences (thread_id, generation)
                    VALUES (?, 1)
                    ON CONFLICT(thread_id) DO NOTHING
                    RETURNING generation
                    """,
                    (thread_id,),
                )
            else:
                cursor = await saver.conn.execute(
                    """
                    UPDATE workflow_fences
                    SET generation = generation + 1
                    WHERE thread_id = ? AND generation = ?
                    RETURNING generation
                    """,
                    (thread_id, expected_generation),
                )
            row = await cursor.fetchone()
            if row is None:
                await saver.conn.rollback()
                raise LeaseLostError(
                    f"Stale recovery fencing generation for thread_id={thread_id!r}: "
                    f"expected={expected_generation}"
                )
            await saver.conn.commit()
        except Exception:
            with suppress(Exception):
                await saver.conn.rollback()
            raise
    return int(row[0])


async def advance_fencing_generation(saver: AsyncSqliteSaver, thread_id: str) -> int:
    """Atomically increment and return the fencing generation for a workflow thread."""
    await ensure_fence_table(saver)
    async with saver.lock:
        await saver.conn.execute("BEGIN IMMEDIATE")
        try:
            cursor = await saver.conn.execute(
                """
                INSERT INTO workflow_fences (thread_id, generation)
                VALUES (?, 1)
                ON CONFLICT(thread_id) DO UPDATE
                SET generation = workflow_fences.generation + 1
                RETURNING generation
                """,
                (thread_id,),
            )
            row = await cursor.fetchone()
            await saver.conn.commit()
        except Exception:
            await saver.conn.rollback()
            raise
    if row is None:
        raise RuntimeError(f"Failed to advance fencing generation for thread_id={thread_id!r}")
    return int(row[0])


class FencedCheckpointSaver(BaseCheckpointSaver[Any]):
    """Checkpoint saver enforcing atomic generation verification inside SQLite transactions."""

    def __init__(
        self,
        inner: AsyncSqliteSaver,
        *,
        expected_generation: int,
        ensure_owned: Callable[[], bool] | None = None,
        before_atomic_write: Callable[[], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__(serde=inner.serde)
        self._inner = inner
        self._expected_generation = expected_generation
        self._ensure_owned = ensure_owned
        self._before_atomic_write = before_atomic_write

    def get_next_version(self, current: str | None, channel: None) -> str:
        return str(self._inner.get_next_version(current, channel))

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return await self._inner.aget_tuple(config)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        async for item in self._inner.alist(config, filter=filter, before=before, limit=limit):
            yield item

    async def _verify_generation_in_tx(self, thread_id: str) -> None:
        """Verify fencing generation inside an active BEGIN IMMEDIATE transaction."""
        cursor = await self._inner.conn.execute(
            "SELECT generation FROM workflow_fences WHERE thread_id = ?",
            (thread_id,),
        )
        row = await cursor.fetchone()
        if row is None or int(row[0]) != self._expected_generation:
            current = int(row[0]) if row is not None else None
            raise LeaseLostError(
                f"Stale fencing generation for thread_id={thread_id!r}: "
                f"expected={self._expected_generation} actual={current}"
            )

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        if self._ensure_owned is not None and not self._ensure_owned():
            raise LeaseLostError("Cannot write checkpoint: worker lease lost")
        if self._before_atomic_write is not None:
            await self._before_atomic_write()

        await ensure_fence_table(self._inner)
        thread_id = str(config["configurable"]["thread_id"])
        checkpoint_ns = str(config["configurable"]["checkpoint_ns"])
        type_, serialized_checkpoint = self._inner.serde.dumps_typed(checkpoint)
        serialized_metadata = json.dumps(
            get_checkpoint_metadata(config, metadata), ensure_ascii=False
        ).encode("utf-8", "ignore")

        async with self._inner.lock:
            await self._inner.conn.execute("BEGIN IMMEDIATE")
            try:
                await self._verify_generation_in_tx(thread_id)
                await self._inner.conn.execute(
                    "INSERT OR REPLACE INTO checkpoints "
                    "(thread_id, checkpoint_ns, checkpoint_id, parent_checkpoint_id, "
                    "type, checkpoint, metadata) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        thread_id,
                        checkpoint_ns,
                        checkpoint["id"],
                        config["configurable"].get("checkpoint_id"),
                        type_,
                        serialized_checkpoint,
                        serialized_metadata,
                    ),
                )
                await self._inner.conn.commit()
            except Exception:
                await self._inner.conn.rollback()
                raise

        return {
            "configurable": {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint["id"],
            }
        }

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        if self._ensure_owned is not None and not self._ensure_owned():
            raise LeaseLostError("Cannot write checkpoint writes: worker lease lost")
        if self._before_atomic_write is not None:
            await self._before_atomic_write()

        await ensure_fence_table(self._inner)
        thread_id = str(config["configurable"]["thread_id"])
        checkpoint_ns = str(config["configurable"]["checkpoint_ns"])
        checkpoint_id = str(config["configurable"]["checkpoint_id"])
        query = (
            "INSERT OR REPLACE INTO writes "
            "(thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, type, value) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            if all(w[0] in WRITES_IDX_MAP for w in writes)
            else "INSERT OR IGNORE INTO writes "
            "(thread_id, checkpoint_ns, checkpoint_id, task_id, idx, channel, type, value) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
        )

        async with self._inner.lock:
            await self._inner.conn.execute("BEGIN IMMEDIATE")
            try:
                await self._verify_generation_in_tx(thread_id)
                async with self._inner.conn.cursor() as cur:
                    await cur.executemany(
                        query,
                        [
                            (
                                thread_id,
                                checkpoint_ns,
                                checkpoint_id,
                                task_id,
                                WRITES_IDX_MAP.get(channel, idx),
                                channel,
                                *self._inner.serde.dumps_typed(value),
                            )
                            for idx, (channel, value) in enumerate(writes)
                        ],
                    )
                await self._inner.conn.commit()
            except Exception:
                await self._inner.conn.rollback()
                raise


class WorkflowWorker:
    """Durable async background worker with lease ownership and atomic checkpoint fencing."""

    def __init__(
        self,
        *,
        session_factory: sessionmaker[Session] | None = None,
        settings: Settings | None = None,
        model_router_factory: Callable[[], ModelRouter] | None = None,
        checkpoint_db_path: Path | None = None,
        poll_interval_seconds: float = 0.2,
        enable_polling: bool = True,
        worker_id: str | None = None,
        lease_duration_seconds: float = 60.0,
        lease_renew_interval_seconds: float | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        if self._settings.checkpoint_provider != "sqlite":
            raise ValueError(
                f"Unsupported checkpoint_provider={self._settings.checkpoint_provider!r}: "
                "Phase 4 only supports SQLite-backed LangGraph checkpoints with atomic "
                "BEGIN IMMEDIATE fencing."
            )
        if (
            self._settings.database_provider == "postgresql"
            and (self._settings.app_env == "production" or self._settings.multi_instance_mode)
        ):
            raise ValueError(
                "Unsupported production configuration: PostgreSQL application database "
                "cannot silently pair with local SQLite workflow checkpoints."
            )
        self._session_factory = session_factory or get_session_factory()
        self._model_router_factory = model_router_factory or get_model_router
        self._checkpoint_db_path = (
            checkpoint_db_path
            if checkpoint_db_path is not None
            else self._settings.resolved_projects_dir / "adb_checkpoints.sqlite"
        )
        self._poll_interval = poll_interval_seconds
        self._enable_polling = enable_polling
        self._worker_id = worker_id or f"worker-{uuid.uuid4().hex[:12]}"
        self._lease_duration = lease_duration_seconds
        self._lease_renew_interval = (
            lease_renew_interval_seconds
            if lease_renew_interval_seconds is not None
            else max(0.05, lease_duration_seconds / 3.0)
        )
        self._wake_event: asyncio.Event | None = None
        self._task: asyncio.Task[None] | None = None
        self._running = False

    @property
    def worker_id(self) -> str:
        """Return this worker instance's unique ownership identifier."""
        return self._worker_id

    @property
    def is_running(self) -> bool:
        """Return True if the background consumer loop is active."""
        return self._running

    @property
    def checkpoint_db_path(self) -> Path:
        """Return path to the persistent LangGraph SQLite checkpoint database."""
        return self._checkpoint_db_path

    async def start(self) -> None:
        """Recover abandoned workflows and start the DB polling loop."""
        if self._running:
            return
        self._checkpoint_db_path.parent.mkdir(parents=True, exist_ok=True)
        await self.recover_on_startup()
        self._wake_event = asyncio.Event()
        self._running = True
        if self._enable_polling:
            self._task = asyncio.create_task(self._consume_loop(), name=f"adb-{self._worker_id}")
        logger.info(
            "WorkflowWorker started worker_id=%s checkpoint_db=%s",
            self._worker_id,
            self._checkpoint_db_path,
        )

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
        logger.info("WorkflowWorker stopped worker_id=%s", self._worker_id)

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

    async def recover_candidate(
        self,
        checkpointer: AsyncSqliteSaver,
        *,
        workflow_run_id: uuid.UUID,
        expected_status: WorkflowStatus,
        expected_worker_id: str | None,
        cancellation_requested: bool = False,
        current_stage: str | None = None,
        max_generation_retries: int = 3,
        before_claim_recovery: Callable[[], Awaitable[None]] | None = None,
        before_advance_generation: Callable[[], Awaitable[None]] | None = None,
        before_retry_advance_generation: Callable[[], Awaitable[None]] | None = None,
        before_finalize_recovery: Callable[[], Awaitable[None]] | None = None,
    ) -> bool:
        """Capture generation, claim recovery, compare-and-advance (with owned retry), finalize."""
        del cancellation_requested  # Authoritative live cancellation is enforced in SQLite.
        expected_gen = await get_fencing_generation(checkpointer, str(workflow_run_id))

        if before_claim_recovery is not None:
            await before_claim_recovery()

        with self._session_factory() as db:
            repo = WorkflowRepository(db)
            claimed = repo.claim_for_recovery(
                workflow_run_id,
                recovery_worker_id=self._worker_id,
                expected_status=expected_status,
                expected_worker_id=expected_worker_id,
                recovery_lease_seconds=self._lease_duration,
            )
            if not claimed:
                return False
            repo.add_event(
                workflow_run_id=workflow_run_id,
                event_type="recovery_started",
                stage=current_stage,
                message=f"Recovery ownership acquired by {self._worker_id}",
            )
            db.commit()

        if before_advance_generation is not None:
            await before_advance_generation()

        # Compare-and-advance prevents a stale recovery lease from invalidating a newer owner.
        # If a valid recovery owner hits a mismatch, revalidate ownership before retrying.
        advanced = False
        try:
            await compare_and_advance_fencing_generation(
                checkpointer,
                str(workflow_run_id),
                expected_generation=expected_gen,
            )
            advanced = True
        except LeaseLostError:
            for retry_attempt in range(1, max_generation_retries + 1):
                if before_retry_advance_generation is not None:
                    await before_retry_advance_generation()

                with self._session_factory() as retry_db:
                    retry_repo = WorkflowRepository(retry_db)
                    still_owns_recovery = retry_repo.verify_and_touch_recovery_ownership(
                        workflow_run_id,
                        recovery_worker_id=self._worker_id,
                        recovery_lease_seconds=self._lease_duration,
                    )
                    if still_owns_recovery:
                        retry_db.commit()

                if not still_owns_recovery:
                    logger.warning(
                        "Aborted stale recovery generation retry workflow_run_id=%s "
                        "worker_id=%s attempt=%s",
                        workflow_run_id,
                        self._worker_id,
                        retry_attempt,
                    )
                    return False

                latest_gen = await get_fencing_generation(checkpointer, str(workflow_run_id))
                try:
                    await compare_and_advance_fencing_generation(
                        checkpointer,
                        str(workflow_run_id),
                        expected_generation=latest_gen,
                    )
                    advanced = True
                    break
                except LeaseLostError:
                    logger.warning(
                        "Recovery generation conflict on retry %s/%s workflow_run_id=%s "
                        "worker_id=%s",
                        retry_attempt,
                        max_generation_retries,
                        workflow_run_id,
                        self._worker_id,
                    )

        if not advanced:
            logger.warning(
                "Aborted recovery after exhausting generation retries workflow_run_id=%s "
                "worker_id=%s",
                workflow_run_id,
                self._worker_id,
            )
            return False

        if before_finalize_recovery is not None:
            await before_finalize_recovery()

        config = {"configurable": {"thread_id": str(workflow_run_id)}}
        ckpt = await checkpointer.aget_tuple(config)  # type: ignore[arg-type]
        if ckpt is not None:
            proposed_status = WorkflowStatus.PENDING
            error_msg = None
        else:
            proposed_status = WorkflowStatus.FAILED
            error_msg = "Workflow lease expired before a persistent checkpoint was saved"

        with self._session_factory() as fin_db:
            fin_repo = WorkflowRepository(fin_db)
            actual_status = fin_repo.finalize_recovery(
                workflow_run_id,
                recovery_worker_id=self._worker_id,
                new_status=proposed_status,
                error_message=error_msg,
            )
            if actual_status is None:
                return False

            if actual_status == WorkflowStatus.CANCELLED:
                event_type = "status_changed"
                event_msg = "Workflow cancelled during recovery finalization"
            elif actual_status == WorkflowStatus.PENDING:
                event_type = "recovery_queued"
                event_msg = (
                    f"Expired workflow (previous owner={expected_worker_id}) "
                    "recovered from checkpoint and re-queued as pending"
                )
            else:
                event_type = "error"
                event_msg = "Expired workflow marked failed: no recoverable checkpoint"

            fin_repo.add_event(
                workflow_run_id=workflow_run_id,
                event_type=event_type,
                stage=current_stage,
                message=event_msg,
            )
            fin_db.commit()
            return True

    async def recover_on_startup(self) -> None:
        """Acquire recovery ownership before revoking generations or reclaiming workflows."""
        self._checkpoint_db_path.parent.mkdir(parents=True, exist_ok=True)
        async with AsyncSqliteSaver.from_conn_string(str(self._checkpoint_db_path)) as checkpointer:
            await ensure_fence_table(checkpointer)
            with self._session_factory() as db:
                repo = WorkflowRepository(db)
                candidates = [
                    (
                        r.id,
                        r.status,
                        r.worker_id,
                        r.cancellation_requested,
                        r.current_stage,
                    )
                    for r in repo.list_expired_running()
                ]
                pending_count = len(repo.list_pending(limit=100))

            recovered_count = 0
            for wf_id, exp_status, exp_worker, cancel_req, stage in candidates:
                if await self.recover_candidate(
                    checkpointer,
                    workflow_run_id=wf_id,
                    expected_status=exp_status,
                    expected_worker_id=exp_worker,
                    cancellation_requested=cancel_req,
                    current_stage=stage,
                ):
                    recovered_count += 1

            if recovered_count or pending_count:
                logger.info(
                    "Startup recovery worker_id=%s reclaimed=%d pending=%d",
                    self._worker_id,
                    recovered_count,
                    pending_count,
                )

    def claim_next_pending(self) -> uuid.UUID | None:
        """Atomically claim the next persisted PENDING workflow with worker_id and lease."""
        with self._session_factory() as db:
            repo = WorkflowRepository(db)
            candidates = repo.list_pending(limit=5)
            for candidate in candidates:
                claimed = repo.claim_pending_workflow(
                    candidate.id,
                    worker_id=self._worker_id,
                    lease_seconds=self._lease_duration,
                )
                if claimed is not None:
                    repo.add_event(
                        workflow_run_id=claimed.id,
                        event_type="status_changed",
                        message=f"Workflow claimed by {self._worker_id}",
                    )
                    db.commit()
                    return claimed.id
        return None

    def renew_workflow_lease(self, workflow_run_id: uuid.UUID) -> bool:
        """Renew the execution lease for a workflow owned by this worker."""
        with self._session_factory() as db:
            repo = WorkflowRepository(db)
            renewed = repo.renew_lease(
                workflow_run_id,
                worker_id=self._worker_id,
                lease_seconds=self._lease_duration,
            )
            if renewed:
                db.commit()
            return renewed

    def _has_active_ownership(self, workflow_run_id: uuid.UUID) -> bool:
        """Verify in SQLite that this worker still holds an unexpired lease."""
        with self._session_factory() as db:
            repo = WorkflowRepository(db)
            ok = repo.verify_and_touch_ownership(workflow_run_id, worker_id=self._worker_id)
            if ok:
                db.commit()
            return ok

    async def _lease_renewal_loop(
        self,
        workflow_run_id: uuid.UUID,
        lease_lost_event: asyncio.Event,
    ) -> None:
        """Periodically renew the lease and signal lease_lost_event immediately on loss."""
        try:
            while True:
                await asyncio.sleep(self._lease_renew_interval)
                renewed = self.renew_workflow_lease(workflow_run_id)
                if not renewed:
                    logger.warning(
                        "Lease ownership lost for workflow_run_id=%s worker_id=%s",
                        workflow_run_id,
                        self._worker_id,
                    )
                    lease_lost_event.set()
                    return
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error(
                "Lease renewal error for workflow_run_id=%s worker_id=%s: %s",
                workflow_run_id,
                self._worker_id,
                str(exc),
            )
            lease_lost_event.set()

    def build_fenced_callbacks(
        self,
        workflow_run_id: uuid.UUID,
        lease_lost_event: asyncio.Event,
    ) -> tuple[
        Callable[[AgentResult[Any], int, int], None],
        Callable[[str, str, str], None],
    ]:
        """Build ownership-fenced persistence callbacks for agent runs and transitions."""

        def _on_agent_result(
            result: AgentResult[Any],
            stage_order: int,
            attempt: int,
        ) -> None:
            if lease_lost_event.is_set():
                return
            with self._session_factory() as cb_db:
                cb_repo = WorkflowRepository(cb_db)
                output_summary: dict[str, Any] = {}
                if result.output is not None:
                    dumped = result.output.model_dump()
                    dumped.pop("records", None)
                    dumped.pop("curated_records", None)
                    dumped.pop("findings", None)
                    output_summary = dumped

                written = cb_repo.add_agent_run_if_owned(
                    workflow_run_id=workflow_run_id,
                    worker_id=self._worker_id,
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
                if written is not None:
                    cb_db.commit()
                else:
                    lease_lost_event.set()

        def _on_transition(from_stage: str, to_stage: str, reason: str) -> None:
            if lease_lost_event.is_set():
                return
            with self._session_factory() as cb_db:
                cb_repo = WorkflowRepository(cb_db)
                written = cb_repo.add_event_if_owned(
                    workflow_run_id=workflow_run_id,
                    worker_id=self._worker_id,
                    event_type="transition",
                    stage=from_stage,
                    message=f"{from_stage} -> {to_stage} ({reason})",
                    payload={"from": from_stage, "to": to_stage, "reason": reason},
                )
                if written is not None:
                    cb_db.commit()
                else:
                    lease_lost_event.set()

        return _on_agent_result, _on_transition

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

    def _load_verified_acquired_sources(
        self,
        *,
        db: Session,
        project: Project,
        raw_item_ids: list[str],
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None, str | None]:
        """Load persisted acquired items and verify asset SHA-256 integrity before execution."""
        if not raw_item_ids:
            return [], None, None

        acq_repo = AcquisitionRepository(db)
        storage_service = build_storage_service(self._settings)
        verified_items: list[dict[str, Any]] = []
        run_ids: list[str] = []
        item_ids_out: list[str] = []
        license_statuses: dict[str, int] = {}

        for raw_id in raw_item_ids:
            try:
                item_uuid = uuid.UUID(str(raw_id))
            except ValueError:
                return [], None, f"Invalid acquired_source_item_id {raw_id!r} on workflow run."

            item = acq_repo.get_item(item_uuid)
            if item is None or item.project_id != project.id:
                return (
                    [],
                    None,
                    f"Acquired source item {raw_id} not found for project {project.id}.",
                )
            if item.acquisition_status != AcquisitionStatus.ACQUIRED.value:
                return (
                    [],
                    None,
                    f"Acquired source item {raw_id} has invalid status "
                    f"{item.acquisition_status!r}.",
                )
            if (
                not item.provenance_metadata
                or not item.relative_storage_path
                or not item.file_checksum
            ):
                return [], None, f"Acquired source item {raw_id} lacks provenance or checksum."

            try:
                asset_bytes = storage_service.read_file(project.slug, item.relative_storage_path)
            except Exception as exc:
                return (
                    [],
                    None,
                    f"Failed reading acquired asset {item.relative_storage_path!r}: {exc}",
                )
            actual_sha = hashlib.sha256(asset_bytes).hexdigest()
            if actual_sha != item.file_checksum:
                return (
                    [],
                    None,
                    f"Checksum mismatch for acquired item {raw_id}: "
                    f"expected {item.file_checksum}, got {actual_sha}.",
                )

            lic_status = item.license_evidence_status
            license_statuses[lic_status] = license_statuses.get(lic_status, 0) + 1
            run_id_str = str(item.acquisition_run_id)
            if run_id_str not in run_ids:
                run_ids.append(run_id_str)
            item_ids_out.append(str(item.id))

            verified_items.append(
                {
                    "verified_persisted": True,
                    "source_item_id": str(item.id),
                    "acquisition_run_id": run_id_str,
                    "provider": item.provider,
                    "provider_item_id": item.provider_item_id,
                    "title": item.title[:200],
                    "creator": item.creator,
                    "source_page_url": item.source_page_url,
                    "relative_storage_path": item.relative_storage_path,
                    "provenance_path": item.provenance_path,
                    "file_checksum": item.file_checksum,
                    "license_evidence_status": lic_status,
                    "rights_review_required": bool(item.rights_review_required),
                }
            )

        summary = {
            "acquisition_run_ids": run_ids,
            "acquired_item_ids": item_ids_out,
            "license_evidence_statuses": license_statuses,
            "rights_review_required": True,
            "commercial_ready": False,
            "release_ready": False,
        }
        return verified_items, summary, None

    def _build_context(self) -> AgentExecutionContext:
        schema_registry = SchemaRegistry(self._settings.resolved_schemas_dir)
        template_registry = TemplateRegistry(
            self._settings.resolved_templates_dir,
            schema_registry,
        )
        prompt_registry = PromptRegistry(self._settings.resolved_prompts_dir)
        storage_service = build_storage_service(self._settings)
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
        """Execute or resume a persisted WorkflowRun with atomic checkpoint fencing."""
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
                claimed = repo.claim_pending_workflow(
                    workflow_run_id,
                    worker_id=self._worker_id,
                    lease_seconds=self._lease_duration,
                )
                if claimed is None:
                    return
                repo.add_event(
                    workflow_run_id=claimed.id,
                    event_type="status_changed",
                    message=f"Workflow execution started by {self._worker_id}",
                )
                db.commit()
                run = claimed
            elif not repo.verify_and_touch_ownership(
                workflow_run_id,
                worker_id=self._worker_id,
                lease_seconds=self._lease_duration,
            ):
                logger.warning(
                    "Aborted execution start: invalid or expired lease "
                    "workflow_run_id=%s worker_id=%s",
                    workflow_run_id,
                    self._worker_id,
                )
                return
            else:
                db.commit()
                run = repo.get_by_id(workflow_run_id)
                if run is None:
                    return

            project = db.get(Project, run.project_id)
            spec = db.get(DatasetSpecification, run.specification_id)
            if project is None or spec is None:
                repo.fail_owned_workflow(
                    workflow_run_id,
                    worker_id=self._worker_id,
                    error_message="Associated project or specification no longer exists",
                )
                db.commit()
                return

            acquired_sources, provenance_summary, acq_error = self._load_verified_acquired_sources(
                db=db,
                project=project,
                raw_item_ids=list(run.acquired_source_item_ids or []),
            )
            if acq_error is not None:
                repo.fail_owned_workflow(
                    workflow_run_id,
                    worker_id=self._worker_id,
                    error_message=acq_error,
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
                "acquired_sources": acquired_sources,
                "provenance_summary": provenance_summary,
                "batch_size": int(spec.generation_configuration.get("batch_size") or 5),
                "enable_targeted_regeneration": bool(run.enable_targeted_regeneration),
                "max_regeneration_attempts": 2,
                "regeneration_attempts": 0,
                "regeneration_outcomes": [],
                "intelligence_reports_history": [],
                "spec_schema_definition": dict(spec.schema_definition or {}),
                "spec_taxonomy": dict(spec.taxonomy or {}),
                "spec_language_requirements": dict(spec.language_requirements or {}),
                "spec_quality_requirements": dict(spec.quality_requirements or {}),
                "spec_acceptance_criteria": dict(spec.acceptance_criteria or {}),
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

        lease_lost_event = asyncio.Event()
        on_agent_result, on_transition = self.build_fenced_callbacks(
            workflow_run_id, lease_lost_event
        )

        def _check_cancel() -> bool:
            if lease_lost_event.is_set():
                return True
            with self._session_factory() as cb_db:
                cb_repo = WorkflowRepository(cb_db)
                latest = cb_repo.get_by_id(workflow_run_id)
                return bool(latest is not None and latest.cancellation_requested)

        def _ensure_owned() -> bool:
            if lease_lost_event.is_set():
                return False
            owned = self._has_active_ownership(workflow_run_id)
            if not owned:
                lease_lost_event.set()
            return owned

        self._checkpoint_db_path.parent.mkdir(parents=True, exist_ok=True)
        renew_task = asyncio.create_task(
            self._lease_renewal_loop(workflow_run_id, lease_lost_event),
            name=f"lease-{workflow_run_id}",
        )
        lease_wait_task = asyncio.create_task(
            lease_lost_event.wait(),
            name=f"lease-wait-{workflow_run_id}",
        )
        graph_task: asyncio.Task[dict[str, Any]] | None = None
        final_state: dict[str, Any] | None = None

        try:
            context = self._build_context()
            async with AsyncSqliteSaver.from_conn_string(
                str(self._checkpoint_db_path)
            ) as raw_checkpointer:
                generation = await advance_fencing_generation(
                    raw_checkpointer, str(workflow_run_id)
                )
                fenced_checkpointer = FencedCheckpointSaver(
                    raw_checkpointer,
                    expected_generation=generation,
                    ensure_owned=_ensure_owned,
                )
                graph = build_dataset_workflow_graph(
                    context=context,
                    on_agent_result=on_agent_result,
                    on_transition=on_transition,
                    check_cancel=_check_cancel,
                    checkpointer=fenced_checkpointer,
                )
                config: dict[str, Any] = {"configurable": {"thread_id": str(workflow_run_id)}}

                async def _run_graph() -> dict[str, Any]:
                    snapshot = await graph.aget_state(config)  # type: ignore[arg-type]
                    if snapshot.values:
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
                            return dict(
                                await graph.ainvoke(None, config=config)  # type: ignore[arg-type]
                            )
                        merged = dict(snapshot.values)
                        merged["human_decision"] = human_decision
                        merged["clarification_request"] = None
                        merged["status"] = "running"
                        merged["enable_targeted_regeneration"] = bool(
                            initial_state["enable_targeted_regeneration"]
                        )
                        merged["resume_from_stage"] = initial_state.get("resume_from_stage")
                        return dict(
                            await graph.ainvoke(merged, config=config)  # type: ignore[arg-type]
                        )
                    return dict(
                        await graph.ainvoke(initial_state, config=config)  # type: ignore[arg-type]
                    )

                graph_task = asyncio.create_task(_run_graph(), name=f"graph-{workflow_run_id}")
                done, _pending = await asyncio.wait(
                    {graph_task, lease_wait_task},
                    return_when=asyncio.FIRST_COMPLETED,
                )

                if lease_lost_event.is_set() or lease_wait_task in done:
                    logger.warning(
                        "Cancelling graph execution after lease loss "
                        "workflow_run_id=%s worker_id=%s",
                        workflow_run_id,
                        self._worker_id,
                    )
                    if not graph_task.done():
                        graph_task.cancel()
                        with suppress(asyncio.CancelledError, LeaseLostError):
                            await graph_task
                    return

                final_state = await graph_task
        except LeaseLostError:
            logger.warning(
                "Aborted graph execution on LeaseLostError workflow_run_id=%s worker_id=%s",
                workflow_run_id,
                self._worker_id,
            )
            return
        except asyncio.CancelledError:
            if lease_lost_event.is_set():
                return
            raise
        except Exception as exc:
            if lease_lost_event.is_set():
                logger.warning(
                    "Suppressing post-lease-loss exception workflow_run_id=%s worker_id=%s",
                    workflow_run_id,
                    self._worker_id,
                )
                return
            logger.exception("Workflow execution error id=%s", workflow_run_id)
            with self._session_factory() as err_db:
                err_repo = WorkflowRepository(err_db)
                updated = err_repo.fail_owned_workflow(
                    workflow_run_id,
                    worker_id=self._worker_id,
                    error_message=str(exc),
                )
                if updated:
                    err_repo.add_event(
                        workflow_run_id=workflow_run_id,
                        event_type="error",
                        message=f"Worker exception: {exc}",
                    )
                    err_db.commit()
            return
        finally:
            renew_task.cancel()
            lease_wait_task.cancel()
            if graph_task is not None and not graph_task.done():
                graph_task.cancel()
                with suppress(asyncio.CancelledError, LeaseLostError):
                    await graph_task
            with suppress(asyncio.CancelledError):
                await renew_task
            with suppress(asyncio.CancelledError):
                await lease_wait_task

        if final_state is None or lease_lost_event.is_set():
            return

        status_str = str(final_state.get("status") or "failed")
        mapped_status = WorkflowStatus(status_str)
        is_terminal = mapped_status in (
            WorkflowStatus.COMPLETED,
            WorkflowStatus.COMPLETED_WITH_WARNINGS,
            WorkflowStatus.FAILED,
            WorkflowStatus.CANCELLED,
        )

        bench_summary = dict(final_state.get("benchmark_result") or {})
        bench_summary.pop("splits", None)

        with self._session_factory() as fin_db:
            fin_repo = WorkflowRepository(fin_db)
            updated = fin_repo.complete_owned_workflow(
                workflow_run_id,
                worker_id=self._worker_id,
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
                    "deduplication_result": final_state.get("deduplication_result"),
                    "validation_result": final_state.get("validation_result"),
                    "export_result": final_state.get("export_result"),
                    "benchmark_result": bench_summary or None,
                    "enable_targeted_regeneration": bool(
                        final_state.get("enable_targeted_regeneration", False)
                    ),
                    "spec_diagnostics_result": final_state.get("spec_diagnostics_result"),
                    "intelligence_report": final_state.get("intelligence_report"),
                    "intelligence_reports_history": (
                        final_state.get("intelligence_reports_history") or []
                    ),
                    "regeneration_attempts": int(
                        final_state.get("regeneration_attempts") or 0
                    ),
                    "regeneration_outcomes": (
                        final_state.get("regeneration_outcomes") or []
                    ),
                    "intelligence_status": final_state.get("intelligence_status"),
                    "remaining_deficiencies": (
                        final_state.get("remaining_deficiencies") or []
                    ),
                },
                completed_at=datetime.now(timezone.utc) if is_terminal else None,
            )
            if updated:
                fin_repo.add_event(
                    workflow_run_id=workflow_run_id,
                    event_type="status_changed",
                    stage=final_state.get("current_stage"),
                    message=f"Workflow reached status={mapped_status.value}",
                )
                fin_db.commit()
                if context.storage_service is not None:
                    fin_project = fin_db.get(Project, run.project_id)
                    if fin_project is not None:
                        ArtifactService(fin_db, context.storage_service).sync_workflow_artifacts(
                            project_id=fin_project.id,
                            project_slug=fin_project.slug,
                            workflow_run_id=workflow_run_id,
                            validation_summary=final_state.get("validation_result"),
                            deduplication_summary=(
                                final_state.get("deduplication_result") or {}
                            ).get("metrics"),
                            benchmark_summary={
                                "total_records": len(final_state.get("curated_records") or [])
                            },
                            export_summary=final_state.get("export_result"),
                        )
            else:
                logger.warning(
                    "Skipped final update for workflow_run_id=%s: ownership lost by worker_id=%s",
                    workflow_run_id,
                    self._worker_id,
                )


_worker_singleton: WorkflowWorker | None = None


def get_workflow_worker() -> WorkflowWorker:
    """Return process-wide WorkflowWorker singleton."""
    global _worker_singleton
    if _worker_singleton is None:
        _worker_singleton = WorkflowWorker()
    return _worker_singleton
