"""LangGraph workflow orchestration and background worker tests."""

import json
import uuid
from pathlib import Path

import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from app.agents import AgentExecutionContext
from app.api.schemas import DatasetSpecCreateRequest, ProjectCreateRequest
from app.core.config import Settings
from app.database.base import Base
from app.database.models import WorkflowStatus
from app.database.repositories import WorkflowRepository
from app.database.session import create_db_engine
from app.llm import LLMProviderName, ModelRouter, OllamaProvider, TaskRoutingRule, TaskType
from app.registries import PromptRegistry, SchemaRegistry, TemplateRegistry
from app.services.project_service import ProjectService
from app.storage import LocalStorage, StorageService
from app.workflows import WorkflowGraphState, build_dataset_workflow_graph
from worker import WorkflowWorker


def _mock_router(settings: Settings, handler: httpx.MockTransport) -> ModelRouter:
    ollama = OllamaProvider(
        default_model="llama3.1:8b",
        client=httpx.AsyncClient(transport=handler),
    )
    router = ModelRouter(settings=settings, providers={LLMProviderName.OLLAMA: ollama})
    for task in (TaskType.RESEARCH, TaskType.GENERATION, TaskType.CONTENT_REVIEW):
        router.registry.set_routing_rule(
            TaskRoutingRule(
                task_type=task,
                preferred_provider=LLMProviderName.OLLAMA,
                preferred_model="llama3.1:8b",
                fallback_provider=None,
            )
        )
    return router


def _make_full_pipeline_transport(
    *,
    invalid_on_first_synth: bool = False,
    review_needs_revision: bool = False,
    fail_planner: bool = False,
) -> httpx.MockTransport:
    synth_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal synth_calls
        body = json.loads(request.content.decode("utf-8"))
        sys_msg = body["messages"][0]["content"]

        if "Planner" in sys_msg:
            if fail_planner:
                return httpx.Response(503, json={"error": "down"})
            content = json.dumps(
                {
                    "needs_clarification": False,
                    "recommended_schema_id": "qa-pairs",
                    "recommended_template_id": "qa-pairs",
                    "stages": [{"name": "gen", "objective": "gen", "expected_output": "rows"}],
                }
            )
        elif "Researcher" in sys_msg:
            content = json.dumps(
                {
                    "sources": [
                        {
                            "name": "Spec",
                            "identifier": "v1",
                            "license_status": "unverified",
                            "suitability": "ok",
                        }
                    ],
                    "unresolved_licensing_questions": [],
                    "gaps": [],
                }
            )
        elif "Synthesizer" in sys_msg:
            synth_calls += 1
            if invalid_on_first_synth and synth_calls == 1:
                records = [{"question": "x", "answer": "y"}]  # missing category -> fails validator
            else:
                records = [
                    {
                        "question": "What is LangGraph?",
                        "answer": "A stateful workflow library.",
                        "category": "factual",
                    }
                ]
            content = json.dumps({"records": records})
        else:
            status = "needs_revision" if review_needs_revision else "passed"
            content = json.dumps(
                {
                    "review_status": status,
                    "findings": [],
                    "licensing_concerns": [],
                    "coverage_gaps": [],
                }
            )

        return httpx.Response(
            200,
            json={
                "model": "llama3.1:8b",
                "message": {"content": content},
                "prompt_eval_count": 8,
                "eval_count": 10,
            },
        )

    return httpx.MockTransport(handler)


async def test_workflow_end_to_end_and_revision_loops(tmp_path: Path) -> None:
    """Workflow executes all 8 agents, revision loops, and max_revisions limits."""
    base_settings = Settings()
    settings = Settings(
        adb_workspace_root=base_settings.adb_workspace_root,
        default_local_model="llama3.1:8b",
    )
    schema_reg = SchemaRegistry(settings.resolved_schemas_dir)
    storage = StorageService(LocalStorage(tmp_path))
    storage.create_project_workspace("wf-proj")

    # 1. Happy path with validator failing once then passing on revision 1
    ctx = AgentExecutionContext(
        model_router=_mock_router(
            settings, _make_full_pipeline_transport(invalid_on_first_synth=True)
        ),
        prompt_registry=PromptRegistry(settings.resolved_prompts_dir),
        schema_registry=schema_reg,
        template_registry=TemplateRegistry(settings.resolved_templates_dir, schema_reg),
        storage_service=storage,
    )
    graph = build_dataset_workflow_graph(context=ctx)
    state: WorkflowGraphState = {
        "workflow_run_id": str(uuid.uuid4()),
        "project_id": str(uuid.uuid4()),
        "project_slug": "wf-proj",
        "project_name": "WF Project",
        "specification_id": str(uuid.uuid4()),
        "dataset_name": "DemoQA",
        "dataset_type": "qa-pairs",
        "description": "Valid dataset description",
        "target_size": 10,
        "schema_id": "qa-pairs",
        "schema_version": "v1",
        "configured_sources": ["local"],
        "batch_size": 1,
        "revision_count": 0,
        "max_revisions": 2,
        "max_retries": 1,
    }
    final_state = await graph.ainvoke(state)
    assert final_state["status"] in ("completed", "completed_with_warnings")
    assert final_state["revision_count"] == 1
    assert final_state["export_result"]["handoff_ready"] is True

    # 2. Reviewer requesting revision beyond max_revisions -> waiting_for_input
    rev_ctx = AgentExecutionContext(
        model_router=_mock_router(
            settings, _make_full_pipeline_transport(review_needs_revision=True)
        ),
        prompt_registry=PromptRegistry(settings.resolved_prompts_dir),
        schema_registry=schema_reg,
        template_registry=TemplateRegistry(settings.resolved_templates_dir, schema_reg),
        storage_service=storage,
    )
    rev_graph = build_dataset_workflow_graph(context=rev_ctx)
    rev_final = await rev_graph.ainvoke({**state, "max_revisions": 1})
    assert rev_final["status"] == "waiting_for_input"
    assert rev_final["revision_count"] == 1


async def test_workflow_clarification_cancellation_and_failure(tmp_path: Path) -> None:
    """Workflow pauses on missing target_size, cancels cleanly, and fails on retry exhaustion."""
    base_settings = Settings()
    settings = Settings(
        adb_workspace_root=base_settings.adb_workspace_root,
        default_local_model="llama3.1:8b",
    )
    schema_reg = SchemaRegistry(settings.resolved_schemas_dir)
    ctx = AgentExecutionContext(
        model_router=_mock_router(settings, _make_full_pipeline_transport()),
        prompt_registry=PromptRegistry(settings.resolved_prompts_dir),
        schema_registry=schema_reg,
        template_registry=TemplateRegistry(settings.resolved_templates_dir, schema_reg),
    )

    graph = build_dataset_workflow_graph(context=ctx)
    paused = await graph.ainvoke(
        {
            "project_name": "P",
            "project_slug": "p",
            "dataset_name": "D",
            "dataset_type": "qa-pairs",
            "description": "Valid",
            "target_size": None,
        }
    )
    assert paused["status"] == "waiting_for_input"
    assert paused["clarification_request"]["stage"] == "planner"

    cancelled_graph = build_dataset_workflow_graph(context=ctx, check_cancel=lambda: True)
    cancelled = await cancelled_graph.ainvoke(
        {
            "project_name": "P",
            "project_slug": "p",
            "dataset_name": "D",
            "dataset_type": "qa-pairs",
            "description": "Valid",
            "target_size": 10,
        }
    )
    assert cancelled["status"] == "cancelled"

    fail_ctx = AgentExecutionContext(
        model_router=_mock_router(settings, _make_full_pipeline_transport(fail_planner=True)),
        prompt_registry=PromptRegistry(settings.resolved_prompts_dir),
        schema_registry=schema_reg,
        template_registry=TemplateRegistry(settings.resolved_templates_dir, schema_reg),
    )
    fail_graph = build_dataset_workflow_graph(context=fail_ctx)
    failed = await fail_graph.ainvoke(
        {
            "project_name": "P",
            "project_slug": "p",
            "dataset_name": "D",
            "dataset_type": "qa-pairs",
            "description": "Valid",
            "target_size": 10,
            "max_retries": 1,
        }
    )
    assert failed["status"] == "failed"


async def test_worker_execution_persistence_dedup_and_shutdown(tmp_path: Path) -> None:
    """WorkflowWorker persists runs/events, prevents duplicate enqueue, and shuts down."""
    db_url = f"sqlite:///{tmp_path / 'worker_test.db'}"
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(db_url)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )

    base_settings = Settings()
    settings = Settings(
        adb_workspace_root=base_settings.adb_workspace_root,
        projects_dir=str(projects_dir),
        database_url=db_url,
        default_local_model="llama3.1:8b",
    )

    with session_factory() as db:
        proj_svc = ProjectService(db=db, storage=StorageService(LocalStorage(projects_dir)))
        proj = proj_svc.create_project(ProjectCreateRequest(name="Worker Proj", category="qa"))
        spec = proj_svc.create_specification(
            proj.id,
            DatasetSpecCreateRequest(
                dataset_name="WorkerQA",
                dataset_type="qa-pairs",
                description="Worker test dataset",
                target_size=5,
            ),
        )
        wf_repo = WorkflowRepository(db)
        run = wf_repo.create_workflow_run(project_id=proj.id, specification_id=spec.id)
        db.commit()
        run_id = run.id

    worker = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        model_router_factory=lambda: _mock_router(settings, _make_full_pipeline_transport()),
        checkpoint_db_path=tmp_path / "ckpt.sqlite",
    )

    assert worker.enqueue(run_id) is True

    # Two workers cannot claim the same pending workflow concurrently
    worker_b = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        model_router_factory=lambda: _mock_router(settings, _make_full_pipeline_transport()),
        checkpoint_db_path=tmp_path / "ckpt.sqlite",
    )
    claimed_a = worker.claim_next_pending()
    claimed_b = worker_b.claim_next_pending()
    assert claimed_a == run_id
    assert claimed_b is None

    await worker.execute_workflow_run(run_id, already_claimed=True)

    with session_factory() as db:
        repo = WorkflowRepository(db)
        persisted = repo.get_by_id(run_id)
        assert persisted is not None
        assert persisted.status in (
            WorkflowStatus.COMPLETED,
            WorkflowStatus.COMPLETED_WITH_WARNINGS,
        )
        assert len(repo.list_agent_runs(run_id)) == 8
        assert len(repo.list_events(run_id)) >= 8

    await worker.start()
    assert worker.is_running is True
    await worker.stop()
    assert worker.is_running is False


async def test_worker_restart_and_checkpoint_recovery(tmp_path: Path) -> None:
    """New worker discovers pending jobs, recovers checkpointed runs, and fails uncheckpointed."""
    import asyncio

    db_url = f"sqlite:///{tmp_path / 'recovery.db'}"
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = tmp_path / "recovery_ckpt.sqlite"
    engine = create_db_engine(db_url)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )

    base_settings = Settings()
    settings = Settings(
        adb_workspace_root=base_settings.adb_workspace_root,
        projects_dir=str(projects_dir),
        database_url=db_url,
        default_local_model="llama3.1:8b",
    )

    with session_factory() as db:
        proj_svc = ProjectService(db=db, storage=StorageService(LocalStorage(projects_dir)))
        proj = proj_svc.create_project(ProjectCreateRequest(name="Recovery Proj", category="qa"))
        spec1 = proj_svc.create_specification(
            proj.id,
            DatasetSpecCreateRequest(
                dataset_name="RecQA1",
                dataset_type="qa-pairs",
                description="Pending across restart",
                target_size=1,
            ),
        )
        spec2 = proj_svc.create_specification(
            proj.id,
            DatasetSpecCreateRequest(
                dataset_name="RecQA2",
                dataset_type="qa-pairs",
                description="Interrupted without checkpoint",
                target_size=1,
            ),
        )
        wf_repo = WorkflowRepository(db)
        pending_run = wf_repo.create_workflow_run(project_id=proj.id, specification_id=spec1.id)
        orphan_running = wf_repo.create_workflow_run(project_id=proj.id, specification_id=spec2.id)
        wf_repo.update_workflow_run(orphan_running, status=WorkflowStatus.RUNNING)
        db.commit()
        pending_id = pending_run.id
        orphan_id = orphan_running.id

    # Worker 1 starts & stops without discarding pending_id; orphan_id is marked FAILED
    worker1 = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        model_router_factory=lambda: _mock_router(settings, _make_full_pipeline_transport()),
        checkpoint_db_path=ckpt_path,
        poll_interval_seconds=0.05,
    )
    await worker1.recover_on_startup()
    await worker1.stop()

    with session_factory() as db:
        repo = WorkflowRepository(db)
        orphan_after = repo.get_by_id(orphan_id)
        assert orphan_after is not None
        assert orphan_after.status == WorkflowStatus.FAILED
        pending_after = repo.get_by_id(pending_id)
        assert pending_after is not None
        assert pending_after.status == WorkflowStatus.PENDING

    # Worker 2 starts and automatically discovers & executes pending_id
    worker2 = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        model_router_factory=lambda: _mock_router(settings, _make_full_pipeline_transport()),
        checkpoint_db_path=ckpt_path,
        poll_interval_seconds=0.05,
    )
    await worker2.start()
    try:
        for _ in range(40):
            with session_factory() as db:
                current = WorkflowRepository(db).get_by_id(pending_id)
                if current is not None and current.status in (
                    WorkflowStatus.COMPLETED,
                    WorkflowStatus.COMPLETED_WITH_WARNINGS,
                ):
                    break
            await asyncio.sleep(0.05)
    finally:
        await worker2.stop()

    with session_factory() as db:
        finished = WorkflowRepository(db).get_by_id(pending_id)
        assert finished is not None
        assert finished.status in (
            WorkflowStatus.COMPLETED,
            WorkflowStatus.COMPLETED_WITH_WARNINGS,
        )

    # Simulate an interrupted RUNNING workflow that HAS a persistent checkpoint
    # and an EXPIRED lease -> Worker 3 recovers it.
    from datetime import datetime, timedelta, timezone

    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as cp:
        ckpt_tuple = await cp.aget_tuple({"configurable": {"thread_id": str(pending_id)}})
        assert ckpt_tuple is not None

    with session_factory() as db:
        repo = WorkflowRepository(db)
        r = repo.get_by_id(pending_id)
        assert r is not None
        repo.update_workflow_run(r, status=WorkflowStatus.RUNNING, completed_at=None)
        r.worker_id = "crashed-worker"
        r.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()

    worker3 = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        model_router_factory=lambda: _mock_router(settings, _make_full_pipeline_transport()),
        checkpoint_db_path=ckpt_path,
    )
    await worker3.recover_on_startup()
    with session_factory() as db:
        recovered = WorkflowRepository(db).get_by_id(pending_id)
        assert recovered is not None
        assert recovered.status == WorkflowStatus.PENDING
        assert recovered.worker_id is None
        assert recovered.lease_expires_at is None


async def test_two_worker_active_lease_protection_and_ownership_fencing(tmp_path: Path) -> None:
    """Active leases protect running jobs; expired leases are recovered; stale workers fenced."""
    import asyncio
    from datetime import datetime, timezone

    db_url = f"sqlite:///{tmp_path / 'lease_test.db'}"
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = tmp_path / "lease_ckpt.sqlite"
    engine = create_db_engine(db_url)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )

    base_settings = Settings()
    settings = Settings(
        adb_workspace_root=base_settings.adb_workspace_root,
        projects_dir=str(projects_dir),
        database_url=db_url,
        default_local_model="llama3.1:8b",
    )

    with session_factory() as db:
        proj_svc = ProjectService(db=db, storage=StorageService(LocalStorage(projects_dir)))
        proj = proj_svc.create_project(ProjectCreateRequest(name="Lease Proj", category="qa"))
        spec = proj_svc.create_specification(
            proj.id,
            DatasetSpecCreateRequest(
                dataset_name="LeaseQA",
                dataset_type="qa-pairs",
                description="Lease protection test",
                target_size=1,
            ),
        )
        wf_repo = WorkflowRepository(db)
        run = wf_repo.create_workflow_run(project_id=proj.id, specification_id=spec.id)
        db.commit()
        run_id = run.id

    worker_a = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        model_router_factory=lambda: _mock_router(settings, _make_full_pipeline_transport()),
        checkpoint_db_path=ckpt_path,
        worker_id="worker-a",
        lease_duration_seconds=0.25,
        lease_renew_interval_seconds=0.08,
    )
    worker_b = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        model_router_factory=lambda: _mock_router(settings, _make_full_pipeline_transport()),
        checkpoint_db_path=ckpt_path,
        worker_id="worker-b",
        lease_duration_seconds=0.25,
        lease_renew_interval_seconds=0.08,
    )

    # 1. Worker A claims the workflow; Worker B cannot claim it simultaneously.
    assert worker_a.claim_next_pending() == run_id
    assert worker_b.claim_next_pending() is None

    with session_factory() as db:
        claimed = WorkflowRepository(db).get_by_id(run_id)
        assert claimed is not None
        assert claimed.worker_id == "worker-a"
        assert claimed.lease_expires_at is not None
        assert claimed.lease_expires_at.tzinfo == timezone.utc
        assert claimed.heartbeat_at is not None
        assert claimed.heartbeat_at.tzinfo == timezone.utc
        initial_expiry = claimed.lease_expires_at

    # 2. Worker B starts while Worker A holds an active lease -> Worker B must NOT touch it.
    await worker_b.recover_on_startup()
    with session_factory() as db:
        still_running = WorkflowRepository(db).get_by_id(run_id)
        assert still_running is not None
        assert still_running.status == WorkflowStatus.RUNNING
        assert still_running.worker_id == "worker-a"

    # 3. Worker A renews its lease; Worker B cannot renew Worker A's lease.
    await asyncio.sleep(0.05)
    assert worker_a.renew_workflow_lease(run_id) is True
    assert worker_b.renew_workflow_lease(run_id) is False
    with session_factory() as db:
        renewed = WorkflowRepository(db).get_by_id(run_id)
        assert renewed is not None
        assert renewed.lease_expires_at is not None
        assert renewed.lease_expires_at > initial_expiry

    # 4. Worker A stops renewing and its lease expires -> Worker B safely recovers it.
    await asyncio.sleep(0.30)
    await worker_b.recover_on_startup()
    with session_factory() as db:
        reclaimed = WorkflowRepository(db).get_by_id(run_id)
        assert reclaimed is not None
        # No checkpoint existed yet, so it is safely marked FAILED (never left RUNNING).
        assert reclaimed.status == WorkflowStatus.FAILED
        assert reclaimed.worker_id is None
        assert reclaimed.lease_expires_at is None

    # 5. Former Worker A cannot overwrite state after ownership was lost.
    with session_factory() as db:
        repo = WorkflowRepository(db)
        assert (
            repo.complete_owned_workflow(
                run_id,
                worker_id="worker-a",
                status=WorkflowStatus.COMPLETED,
                current_stage="exporter",
                revision_count=0,
                clarification_request=None,
                warnings=[],
                errors=[],
                output_summary={},
                completed_at=datetime.now(timezone.utc),
            )
            is False
        )
        assert (
            repo.fail_owned_workflow(
                run_id,
                worker_id="worker-a",
                error_message="stale worker error",
            )
            is False
        )


async def test_active_execution_lease_loss_cancels_graph_and_fences_callbacks(
    tmp_path: Path,
) -> None:
    """Tests A, B, C: active execution cancels on lease loss, callbacks & finalization fenced."""
    import asyncio
    from datetime import datetime, timedelta, timezone

    from app.agents import AgentExecutionStatus, AgentName, AgentResult
    from app.agents.planner.agent import PlannerOutput

    db_url = f"sqlite:///{tmp_path / 'race.db'}"
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = tmp_path / "race_ckpt.sqlite"
    engine = create_db_engine(db_url)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )

    base_settings = Settings()
    settings = Settings(
        adb_workspace_root=base_settings.adb_workspace_root,
        projects_dir=str(projects_dir),
        database_url=db_url,
        default_local_model="llama3.1:8b",
    )

    with session_factory() as db:
        proj_svc = ProjectService(db=db, storage=StorageService(LocalStorage(projects_dir)))
        proj = proj_svc.create_project(ProjectCreateRequest(name="Race Proj", category="qa"))
        spec = proj_svc.create_specification(
            proj.id,
            DatasetSpecCreateRequest(
                dataset_name="RaceQA",
                dataset_type="qa-pairs",
                description="Race test",
                target_size=1,
            ),
        )
        run = WorkflowRepository(db).create_workflow_run(
            project_id=proj.id,
            specification_id=spec.id,
        )
        db.commit()
        run_id = run.id

    agent_entered = asyncio.Event()

    class SlowMockTransport(httpx.AsyncBaseTransport):
        def __init__(self, inner: httpx.MockTransport) -> None:
            self._inner = inner

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            agent_entered.set()
            # Block until cancelled by lease-loss fencing
            await asyncio.sleep(10.0)
            return self._inner.handle_request(request)

    def make_slow_router() -> ModelRouter:
        ollama = OllamaProvider(
            default_model="llama3.1:8b",
            client=httpx.AsyncClient(
                transport=SlowMockTransport(_make_full_pipeline_transport())
            ),
        )
        router = ModelRouter(settings=settings, providers={LLMProviderName.OLLAMA: ollama})
        for t in (TaskType.RESEARCH, TaskType.GENERATION, TaskType.CONTENT_REVIEW):
            router.registry.set_routing_rule(
                TaskRoutingRule(
                    task_type=t,
                    preferred_provider=LLMProviderName.OLLAMA,
                    preferred_model="llama3.1:8b",
                    fallback_provider=None,
                )
            )
        return router

    # Test C: Finalization fails when lease expired even if worker_id is unchanged
    worker_c = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        model_router_factory=lambda: _mock_router(settings, _make_full_pipeline_transport()),
        checkpoint_db_path=ckpt_path,
        worker_id="worker-c",
        lease_duration_seconds=0.2,
    )
    assert worker_c.claim_next_pending() == run_id
    with session_factory() as db:
        repo = WorkflowRepository(db)
        r = repo.get_by_id(run_id)
        assert r is not None
        r.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()

        assert (
            repo.complete_owned_workflow(
                run_id,
                worker_id="worker-c",
                status=WorkflowStatus.COMPLETED,
                current_stage="exporter",
                revision_count=0,
                clarification_request=None,
                warnings=[],
                errors=[],
                output_summary={},
                completed_at=datetime.now(timezone.utc),
            )
            is False
        )
        assert (
            repo.fail_owned_workflow(
                run_id,
                worker_id="worker-c",
                error_message="expired",
            )
            is False
        )
        # Re-queue for Test A
        assert repo.reclaim_expired_workflow(
            run_id,
            expected_worker_id="worker-c",
            new_status=WorkflowStatus.PENDING,
        )
        db.commit()

    # Test A: Active execution loses lease -> graph task cancelled, no post-loss writes
    worker_a = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        model_router_factory=make_slow_router,
        checkpoint_db_path=ckpt_path,
        worker_id="worker-a",
        lease_duration_seconds=1.0,
        lease_renew_interval_seconds=0.05,
    )
    assert worker_a.claim_next_pending() == run_id
    exec_task = asyncio.create_task(
        worker_a.execute_workflow_run(run_id, already_claimed=True)
    )
    await asyncio.wait_for(agent_entered.wait(), timeout=2.0)

    # Simulate lease expiry & Worker B reclaiming the workflow while Worker A is blocked
    with session_factory() as db:
        repo = WorkflowRepository(db)
        r = repo.get_by_id(run_id)
        assert r is not None
        r.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()

    worker_b = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        model_router_factory=lambda: _mock_router(settings, _make_full_pipeline_transport()),
        checkpoint_db_path=ckpt_path,
        worker_id="worker-b",
    )
    await worker_b.recover_on_startup()

    # Worker A's renewal loop detects lease loss and cancels exec_task promptly
    await asyncio.wait_for(exec_task, timeout=2.0)

    with session_factory() as db:
        repo = WorkflowRepository(db)
        after_loss = repo.get_by_id(run_id)
        assert after_loss is not None
        # Reclaimed by Worker B as PENDING because LangGraph saved the initial checkpoint
        assert after_loss.status == WorkflowStatus.PENDING
        assert after_loss.worker_id is None
        assert len(repo.list_agent_runs(run_id)) == 0

    # Test B: Stale callbacks cannot persist AgentRun or WorkflowEvent after ownership loss
    lease_lost_flag = asyncio.Event()
    on_agent, on_trans = worker_a.build_fenced_callbacks(run_id, lease_lost_flag)
    now = datetime.now(timezone.utc)
    on_agent(
        AgentResult[PlannerOutput](
            agent_name=AgentName.PLANNER,
            status=AgentExecutionStatus.SUCCESS,
            output=PlannerOutput(),
            started_at=now,
            completed_at=now,
            duration_ms=1.0,
        ),
        1,
        1,
    )
    on_trans("planner", "researcher", "stale")
    assert lease_lost_flag.is_set()
    with session_factory() as db:
        repo = WorkflowRepository(db)
        assert len(repo.list_agent_runs(run_id)) == 0
        assert not any(
            e.message == "planner -> researcher (stale)" for e in repo.list_events(run_id)
        )


async def test_atomic_checkpoint_fencing_toctou_race_and_crash_recovery(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tests A, B, C, D: atomic checkpoint fencing blocks TOCTOU races & crash during reclaim."""
    import asyncio
    from datetime import datetime, timedelta, timezone

    from langgraph.checkpoint.base import empty_checkpoint
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    from worker.runner import FencedCheckpointSaver, LeaseLostError, advance_fencing_generation

    ckpt_path = tmp_path / "atomic_fence_ckpt.sqlite"
    thread_id = str(uuid.uuid4())

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        gen1 = await advance_fencing_generation(raw_saver, thread_id)
        assert gen1 == 1

        saver_a = FencedCheckpointSaver(raw_saver, expected_generation=gen1)
        cp1 = empty_checkpoint()
        cp1["id"] = "cp-1"
        base_cfg = {"configurable": {"thread_id": thread_id, "checkpoint_ns": ""}}
        await saver_a.aput(base_cfg, cp1, {"source": "loop", "step": 1, "parents": {}}, {})

        # Test A: Pause Worker A after ensure_owned() but before BEGIN IMMEDIATE in aput()
        entered_put = asyncio.Event()
        release_put = asyncio.Event()

        async def pause_before_write() -> None:
            entered_put.set()
            await release_put.wait()

        paused_saver_a = FencedCheckpointSaver(
            raw_saver,
            expected_generation=gen1,
            ensure_owned=lambda: True,
            before_atomic_write=pause_before_write,
        )
        cp2 = empty_checkpoint()
        cp2["id"] = "cp-2-stale"
        put_task = asyncio.create_task(
            paused_saver_a.aput(base_cfg, cp2, {"source": "loop", "step": 2, "parents": {}}, {})
        )
        await asyncio.wait_for(entered_put.wait(), timeout=2.0)

        # Worker B reclaims and advances fencing generation while Worker A is paused
        gen2 = await advance_fencing_generation(raw_saver, thread_id)
        assert gen2 == 2
        release_put.set()

        with pytest.raises(LeaseLostError):
            await put_task

        preserved = await raw_saver.aget_tuple({"configurable": {"thread_id": thread_id}})
        assert preserved is not None
        assert preserved.checkpoint["id"] == "cp-1"

        # Test B: Repeat TOCTOU race for aput_writes()
        entered_writes = asyncio.Event()
        release_writes = asyncio.Event()

        async def pause_before_writes() -> None:
            entered_writes.set()
            await release_writes.wait()

        paused_writes_a = FencedCheckpointSaver(
            raw_saver,
            expected_generation=gen2,
            ensure_owned=lambda: True,
            before_atomic_write=pause_before_writes,
        )
        cp1_cfg = {
            "configurable": {"thread_id": thread_id, "checkpoint_ns": "", "checkpoint_id": "cp-1"}
        }
        writes_task = asyncio.create_task(
            paused_writes_a.aput_writes(cp1_cfg, [("stale_chan", "bad_val")], "task-stale")
        )
        await asyncio.wait_for(entered_writes.wait(), timeout=2.0)

        gen3 = await advance_fencing_generation(raw_saver, thread_id)
        assert gen3 == 3
        release_writes.set()

        with pytest.raises(LeaseLostError):
            await writes_task

        preserved_after_writes = await raw_saver.aget_tuple(
            {"configurable": {"thread_id": thread_id}}
        )
        assert preserved_after_writes is not None
        assert not preserved_after_writes.pending_writes

        # Test C: New owner with gen3 can write & resume from preserved checkpoint
        saver_b = FencedCheckpointSaver(raw_saver, expected_generation=gen3)
        cp3 = empty_checkpoint()
        cp3["id"] = "cp-3-owner-b"
        await saver_b.aput(cp1_cfg, cp3, {"source": "loop", "step": 3, "parents": {}}, {})
        latest = await raw_saver.aget_tuple({"configurable": {"thread_id": thread_id}})
        assert latest is not None
        assert latest.checkpoint["id"] == "cp-3-owner-b"

    # Test D: Crash during reclamation leaves old generation revoked & workflow recoverable
    db_url = f"sqlite:///{tmp_path / 'crash_reclaim.db'}"
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(db_url)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    base_settings = Settings()
    settings = Settings(
        adb_workspace_root=base_settings.adb_workspace_root,
        projects_dir=str(projects_dir),
        database_url=db_url,
        default_local_model="llama3.1:8b",
    )

    with session_factory() as db:
        proj = ProjectService(
            db=db, storage=StorageService(LocalStorage(projects_dir))
        ).create_project(ProjectCreateRequest(name="Crash Proj", category="qa"))
        spec = ProjectService(
            db=db, storage=StorageService(LocalStorage(projects_dir))
        ).create_specification(
            proj.id,
            DatasetSpecCreateRequest(
                dataset_name="CrashQA",
                dataset_type="qa-pairs",
                description="Crash reclaim",
                target_size=1,
            ),
        )
        run = WorkflowRepository(db).create_workflow_run(
            project_id=proj.id, specification_id=spec.id
        )
        run.status = WorkflowStatus.RUNNING
        run.worker_id = "old-worker"
        run.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()
        crash_run_id = run.id

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        old_gen = await advance_fencing_generation(raw_saver, str(crash_run_id))
        cp_init = empty_checkpoint()
        cp_init["id"] = "cp-init"
        await FencedCheckpointSaver(raw_saver, expected_generation=old_gen).aput(
            {"configurable": {"thread_id": str(crash_run_id), "checkpoint_ns": ""}},
            cp_init,
            {"source": "loop", "step": 1, "parents": {}},
            {},
        )

    def crash_reclaim(*_args: object, **_kwargs: object) -> bool:
        raise RuntimeError("simulated crash during reclaim")

    monkeypatch.setattr(WorkflowRepository, "finalize_recovery", crash_reclaim)
    worker_crash = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        checkpoint_db_path=ckpt_path,
        worker_id="worker-crash",
    )
    with pytest.raises(RuntimeError, match="simulated crash during reclaim"):
        await worker_crash.recover_on_startup()

    # Old generation was already revoked before the crash!
    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        with pytest.raises(LeaseLostError):
            await FencedCheckpointSaver(raw_saver, expected_generation=old_gen).aput(
                {"configurable": {"thread_id": str(crash_run_id), "checkpoint_ns": ""}},
                empty_checkpoint(),
                {"source": "loop", "step": 2, "parents": {}},
                {},
            )

    # Undo crash, expire recovery lease, and recover cleanly; only one worker can claim
    monkeypatch.undo()
    with session_factory() as db:
        wf = WorkflowRepository(db).get_by_id(crash_run_id)
        assert wf is not None
        wf.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()
    await worker_crash.recover_on_startup()
    worker_rival = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        checkpoint_db_path=ckpt_path,
        worker_id="worker-rival",
    )
    claim1 = worker_crash.claim_next_pending()
    claim2 = worker_rival.claim_next_pending()
    assert claim1 == crash_run_id
    assert claim2 is None


async def test_serialized_recovery_ownership_crash_boundaries_and_expired_start(
    tmp_path: Path,
) -> None:
    """Tests A, B, C, D, E: recovery serialization, stale snapshot, crashes, expired start."""
    import asyncio
    from datetime import datetime, timedelta, timezone

    from langgraph.checkpoint.base import empty_checkpoint
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    from worker.runner import FencedCheckpointSaver, LeaseLostError, advance_fencing_generation

    db_url = f"sqlite:///{tmp_path / 'rec_coord.db'}"
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = tmp_path / "rec_coord_ckpt.sqlite"
    engine = create_db_engine(db_url)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    base_settings = Settings()
    settings = Settings(
        adb_workspace_root=base_settings.adb_workspace_root,
        projects_dir=str(projects_dir),
        database_url=db_url,
        default_local_model="llama3.1:8b",
    )

    with session_factory() as db:
        proj_svc = ProjectService(db=db, storage=StorageService(LocalStorage(projects_dir)))
        proj = proj_svc.create_project(ProjectCreateRequest(name="RecCoord", category="qa"))
        spec = proj_svc.create_specification(
            proj.id,
            DatasetSpecCreateRequest(
                dataset_name="RecCoordQA",
                dataset_type="qa-pairs",
                description="Recovery coordination",
                target_size=1,
            ),
        )
        run_a = WorkflowRepository(db).create_workflow_run(
            project_id=proj.id, specification_id=spec.id
        )
        run_a.status = WorkflowStatus.RUNNING
        run_a.worker_id = "dead-worker"
        run_a.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=10)
        db.commit()
        run_id = run_a.id

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        old_gen = await advance_fencing_generation(raw_saver, str(run_id))
        cp = empty_checkpoint()
        cp["id"] = "cp-preserved"
        await FencedCheckpointSaver(raw_saver, expected_generation=old_gen).aput(
            {"configurable": {"thread_id": str(run_id), "checkpoint_ns": ""}},
            cp,
            {"source": "loop", "step": 1, "parents": {}},
            {},
        )

    # Test A: Two recovery workers race concurrently -> only one claims & advances generation once
    r1 = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        checkpoint_db_path=ckpt_path,
        worker_id="rec-1",
    )
    r2 = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        checkpoint_db_path=ckpt_path,
        worker_id="rec-2",
    )
    await asyncio.gather(r1.recover_on_startup(), r2.recover_on_startup())

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        row = await (
            await raw_saver.conn.execute(
                "SELECT generation FROM workflow_fences WHERE thread_id = ?", (str(run_id),)
            )
        ).fetchone()
        assert row is not None
        assert int(row[0]) == old_gen + 1

    with session_factory() as db:
        repo = WorkflowRepository(db)
        wf = repo.get_by_id(run_id)
        assert wf is not None
        assert wf.status == WorkflowStatus.PENDING
        started_events = [
            e for e in repo.list_events(run_id) if e.event_type == "recovery_started"
        ]
        assert len(started_events) == 1

    # Test B: Stale recovery snapshot cannot invalidate new execution owner C
    with session_factory() as db:
        repo = WorkflowRepository(db)
        wf = repo.get_by_id(run_id)
        assert wf is not None
        repo.update_workflow_run(wf, status=WorkflowStatus.RUNNING)
        wf.worker_id = "old-owner-b"
        wf.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()

    worker_rec_b = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        checkpoint_db_path=ckpt_path,
        worker_id="rec-b",
    )
    await worker_rec_b.recover_on_startup()

    worker_c = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        checkpoint_db_path=ckpt_path,
        worker_id="exec-c",
    )
    assert worker_c.claim_next_pending() == run_id
    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        gen_c = await advance_fencing_generation(raw_saver, str(run_id))

    # Stale recovery worker A attempts recover_candidate with its stale snapshot
    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        stale_ok = await r1.recover_candidate(
            raw_saver,
            workflow_run_id=run_id,
            expected_status=WorkflowStatus.RUNNING,
            expected_worker_id="old-owner-b",
            cancellation_requested=False,
            current_stage=None,
        )
        assert stale_ok is False
        row_after = await (
            await raw_saver.conn.execute(
                "SELECT generation FROM workflow_fences WHERE thread_id = ?", (str(run_id),)
            )
        ).fetchone()
        assert row_after is not None and int(row_after[0]) == gen_c
        # Worker C can still write checkpoints with gen_c
        cp_c = empty_checkpoint()
        cp_c["id"] = "cp-by-c"
        await FencedCheckpointSaver(raw_saver, expected_generation=gen_c).aput(
            {"configurable": {"thread_id": str(run_id), "checkpoint_ns": ""}},
            cp_c,
            {"source": "loop", "step": 2, "parents": {}},
            {},
        )

    # Test C: Crash after acquiring RECOVERING ownership, before advancing generation
    with session_factory() as db:
        repo = WorkflowRepository(db)
        wf = repo.get_by_id(run_id)
        assert wf is not None
        wf.status = WorkflowStatus.RUNNING
        wf.worker_id = "crashed-exec"
        wf.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()

    async def crash_before_gen() -> None:
        raise RuntimeError("crash after recovery claim")

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        with pytest.raises(RuntimeError, match="crash after recovery claim"):
            await r1.recover_candidate(
                raw_saver,
                workflow_run_id=run_id,
                expected_status=WorkflowStatus.RUNNING,
                expected_worker_id="crashed-exec",
                cancellation_requested=False,
                current_stage=None,
                before_advance_generation=crash_before_gen,
            )

    # Normal execution worker cannot claim RECOVERING workflow
    assert worker_c.claim_next_pending() is None

    # Expire recovery lease -> r2 safely continues recovery
    with session_factory() as db:
        repo = WorkflowRepository(db)
        wf = repo.get_by_id(run_id)
        assert wf is not None
        assert wf.status == WorkflowStatus.RECOVERING
        wf.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()

    await r2.recover_on_startup()
    with session_factory() as db:
        wf = WorkflowRepository(db).get_by_id(run_id)
        assert wf is not None
        assert wf.status == WorkflowStatus.PENDING

    # Test D: Crash after advancing generation, before finalizing recovery
    with session_factory() as db:
        repo = WorkflowRepository(db)
        wf = repo.get_by_id(run_id)
        assert wf is not None
        wf.status = WorkflowStatus.RUNNING
        wf.worker_id = "crashed-exec-2"
        wf.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()

    async def crash_before_fin() -> None:
        raise RuntimeError("crash after generation advance")

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        with pytest.raises(RuntimeError, match="crash after generation advance"):
            await r1.recover_candidate(
                raw_saver,
                workflow_run_id=run_id,
                expected_status=WorkflowStatus.RUNNING,
                expected_worker_id="crashed-exec-2",
                cancellation_requested=False,
                current_stage=None,
                before_finalize_recovery=crash_before_fin,
            )
        # Old gen_c is already revoked
        with pytest.raises(LeaseLostError):
            await FencedCheckpointSaver(raw_saver, expected_generation=gen_c).aput(
                {"configurable": {"thread_id": str(run_id), "checkpoint_ns": ""}},
                empty_checkpoint(),
                {"source": "loop", "step": 3, "parents": {}},
                {},
            )

    with session_factory() as db:
        wf = WorkflowRepository(db).get_by_id(run_id)
        assert wf is not None
        wf.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        db.commit()

    await r2.recover_on_startup()
    with session_factory() as db:
        wf = WorkflowRepository(db).get_by_id(run_id)
        assert wf is not None
        assert wf.status == WorkflowStatus.PENDING

    # Test E: Expired execution cannot start even if worker_id matches
    llm_called = False

    def fail_if_called_router() -> ModelRouter:
        nonlocal llm_called
        llm_called = True
        return _mock_router(settings, _make_full_pipeline_transport())

    with session_factory() as db:
        wf = WorkflowRepository(db).get_by_id(run_id)
        assert wf is not None
        wf.status = WorkflowStatus.RUNNING
        wf.worker_id = "worker-e"
        wf.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        gen_before_e = await (
            await raw_saver.conn.execute(
                "SELECT generation FROM workflow_fences WHERE thread_id = ?", (str(run_id),)
            )
        ).fetchone()
        assert gen_before_e is not None

    worker_e = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        model_router_factory=fail_if_called_router,
        checkpoint_db_path=ckpt_path,
        worker_id="worker-e",
    )
    await worker_e.execute_workflow_run(run_id, already_claimed=True)
    assert llm_called is False
    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        gen_after_e = await (
            await raw_saver.conn.execute(
                "SELECT generation FROM workflow_fences WHERE thread_id = ?", (str(run_id),)
            )
        ).fetchone()
        assert gen_after_e == gen_before_e


async def test_stale_recovery_fencing_authoritative_cancellation_and_startup_lease_extension(
    tmp_path: Path,
) -> None:
    """Deterministic tests for stale recovery fencing, live cancellation, and startup renewal."""
    import asyncio
    from datetime import datetime, timedelta, timezone

    from langgraph.checkpoint.base import empty_checkpoint
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    from worker.runner import (
        FencedCheckpointSaver,
        advance_fencing_generation,
        get_fencing_generation,
    )

    db_url = f"sqlite:///{tmp_path / 'final_hardening.db'}"
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = tmp_path / "final_hardening_ckpt.sqlite"
    engine = create_db_engine(db_url)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    base_settings = Settings()
    settings = Settings(
        adb_workspace_root=base_settings.adb_workspace_root,
        projects_dir=str(projects_dir),
        database_url=db_url,
        default_local_model="llama3.1:8b",
    )

    with session_factory() as db:
        proj_svc = ProjectService(db=db, storage=StorageService(LocalStorage(projects_dir)))
        proj = proj_svc.create_project(ProjectCreateRequest(name="Hardening", category="qa"))
        spec = proj_svc.create_specification(
            proj.id,
            DatasetSpecCreateRequest(
                dataset_name="HardeningQA",
                dataset_type="qa-pairs",
                description="Final hardening",
                target_size=1,
            ),
        )
        repo = WorkflowRepository(db)
        run1 = repo.create_workflow_run(project_id=proj.id, specification_id=spec.id)
        run1.status = WorkflowStatus.RUNNING
        run1.worker_id = "dead-1"
        run1.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)

        run2 = repo.create_workflow_run(project_id=proj.id, specification_id=spec.id)
        run2.status = WorkflowStatus.RUNNING
        run2.worker_id = "dead-2"
        run2.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)

        run3 = repo.create_workflow_run(project_id=proj.id, specification_id=spec.id)
        run3.status = WorkflowStatus.RUNNING
        run3.worker_id = "dead-3"
        run3.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)

        run4 = repo.create_workflow_run(project_id=proj.id, specification_id=spec.id)
        db.commit()
        id1, id2, id3, id4 = run1.id, run2.id, run3.id, run4.id

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        for wid in (id1, id2, id3):
            g = await advance_fencing_generation(raw_saver, str(wid))
            cp = empty_checkpoint()
            cp["id"] = f"cp-{wid}"
            await FencedCheckpointSaver(raw_saver, expected_generation=g).aput(
                {"configurable": {"thread_id": str(wid), "checkpoint_ns": ""}},
                cp,
                {"source": "loop", "step": 1, "parents": {}},
                {},
            )

    # 1a. Stale recovery worker A pauses after claim_for_recovery; B recovers; C starts.
    worker_a = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        checkpoint_db_path=ckpt_path,
        worker_id="rec-a",
        lease_duration_seconds=30.0,
    )
    worker_b = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        checkpoint_db_path=ckpt_path,
        worker_id="rec-b",
        lease_duration_seconds=30.0,
    )
    worker_c = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        checkpoint_db_path=ckpt_path,
        worker_id="exec-c",
        lease_duration_seconds=30.0,
    )

    entered_a = asyncio.Event()
    release_a = asyncio.Event()

    async def pause_a_before_gen() -> None:
        entered_a.set()
        await release_a.wait()

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        task_a = asyncio.create_task(
            worker_a.recover_candidate(
                raw_saver,
                workflow_run_id=id1,
                expected_status=WorkflowStatus.RUNNING,
                expected_worker_id="dead-1",
                before_advance_generation=pause_a_before_gen,
            )
        )
        await asyncio.wait_for(entered_a.wait(), timeout=2.0)

        # Expire A's recovery lease; B recovers id1; C claims & advances generation
        with session_factory() as db:
            w = WorkflowRepository(db).get_by_id(id1)
            assert w is not None
            w.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()

        assert await worker_b.recover_candidate(
            raw_saver,
            workflow_run_id=id1,
            expected_status=WorkflowStatus.RECOVERING,
            expected_worker_id="rec-a",
        )
        assert worker_c.claim_next_pending() == id1
        gen_c = await advance_fencing_generation(raw_saver, str(id1))

        # Resume stale A -> must NOT advance generation or invalidate C
        release_a.set()
        assert await task_a is False
        assert await get_fencing_generation(raw_saver, str(id1)) == gen_c

        cp_c = empty_checkpoint()
        cp_c["id"] = "cp-c-valid"
        await FencedCheckpointSaver(raw_saver, expected_generation=gen_c).aput(
            {"configurable": {"thread_id": str(id1), "checkpoint_ns": ""}},
            cp_c,
            {"source": "loop", "step": 2, "parents": {}},
            {},
        )

    # 1b. Stale recovery worker A pauses after advancing generation, before finalize_recovery
    entered_fin = asyncio.Event()
    release_fin = asyncio.Event()

    async def pause_a_before_fin() -> None:
        entered_fin.set()
        await release_fin.wait()

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        task_a2 = asyncio.create_task(
            worker_a.recover_candidate(
                raw_saver,
                workflow_run_id=id2,
                expected_status=WorkflowStatus.RUNNING,
                expected_worker_id="dead-2",
                before_finalize_recovery=pause_a_before_fin,
            )
        )
        await asyncio.wait_for(entered_fin.wait(), timeout=2.0)

        with session_factory() as db:
            w2 = WorkflowRepository(db).get_by_id(id2)
            assert w2 is not None
            w2.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()

        assert await worker_b.recover_candidate(
            raw_saver,
            workflow_run_id=id2,
            expected_status=WorkflowStatus.RECOVERING,
            expected_worker_id="rec-a",
        )
        assert worker_c.claim_next_pending() == id2
        gen_c2 = await advance_fencing_generation(raw_saver, str(id2))

        release_fin.set()
        assert await task_a2 is False
        assert await get_fencing_generation(raw_saver, str(id2)) == gen_c2

    # 2. Cancellation arriving after initial snapshot & before finalize_recovery -> CANCELLED
    async def cancel_mid_recovery() -> None:
        with session_factory() as db:
            w3 = WorkflowRepository(db).get_by_id(id3)
            assert w3 is not None
            w3.cancellation_requested = True
            db.commit()

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        assert await worker_b.recover_candidate(
            raw_saver,
            workflow_run_id=id3,
            expected_status=WorkflowStatus.RUNNING,
            expected_worker_id="dead-3",
            cancellation_requested=False,
            before_finalize_recovery=cancel_mid_recovery,
        )

    with session_factory() as db:
        repo = WorkflowRepository(db)
        w3_final = repo.get_by_id(id3)
        assert w3_final is not None
        assert w3_final.status == WorkflowStatus.CANCELLED
        assert w3_final.completed_at is not None
        assert any(
            "cancelled during recovery" in e.message.lower() for e in repo.list_events(id3)
        )

    # 3. Execution-start validation extends a nearly expired lease and blocks expired/mismatched
    exec_worker = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        model_router_factory=lambda: _mock_router(settings, _make_full_pipeline_transport()),
        checkpoint_db_path=ckpt_path,
        worker_id="exec-renew",
        lease_duration_seconds=30.0,
    )
    assert exec_worker.claim_next_pending() == id4
    nearly_expired = datetime.now(timezone.utc) + timedelta(seconds=0.1)
    with session_factory() as db:
        w4 = WorkflowRepository(db).get_by_id(id4)
        assert w4 is not None
        w4.lease_expires_at = nearly_expired
        db.commit()

    # Mismatched worker cannot renew
    with session_factory() as db:
        assert (
            WorkflowRepository(db).verify_and_touch_ownership(
                id4, worker_id="wrong-worker", lease_seconds=30.0
            )
            is False
        )

    # Valid nearly-expired execution starts, extends lease, and completes
    await exec_worker.execute_workflow_run(id4, already_claimed=True)
    with session_factory() as db:
        w4_done = WorkflowRepository(db).get_by_id(id4)
        assert w4_done is not None
        assert w4_done.status in (
            WorkflowStatus.COMPLETED,
            WorkflowStatus.COMPLETED_WITH_WARNINGS,
        )


@pytest.mark.asyncio
async def test_recovery_generation_conflict_retry_and_lease_loss_abort(tmp_path: Path) -> None:
    """Valid recovery owner retries generation conflicts; expired recovery owner aborts."""
    import asyncio
    from datetime import datetime, timedelta, timezone

    from langgraph.checkpoint.base import empty_checkpoint
    from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

    from worker.runner import (
        FencedCheckpointSaver,
        advance_fencing_generation,
        get_fencing_generation,
    )

    db_url = f"sqlite:///{tmp_path / 'conflict_retry.db'}"
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = tmp_path / "conflict_retry_ckpt.sqlite"
    engine = create_db_engine(db_url)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )
    base_settings = Settings()
    settings = Settings(
        adb_workspace_root=base_settings.adb_workspace_root,
        projects_dir=str(projects_dir),
        database_url=db_url,
        default_local_model="llama3.1:8b",
    )

    with session_factory() as db:
        proj_svc = ProjectService(db=db, storage=StorageService(LocalStorage(projects_dir)))
        proj = proj_svc.create_project(ProjectCreateRequest(name="RetryConflict", category="qa"))
        spec = proj_svc.create_specification(
            proj.id,
            DatasetSpecCreateRequest(
                dataset_name="RetryConflictQA",
                dataset_type="qa-pairs",
                description="Recovery conflict retry test",
                target_size=1,
            ),
        )
        repo = WorkflowRepository(db)
        w1 = repo.create_workflow_run(project_id=proj.id, specification_id=spec.id)
        w1.status = WorkflowStatus.RUNNING
        w1.worker_id = "dead-1"
        w1.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        w2 = repo.create_workflow_run(project_id=proj.id, specification_id=spec.id)
        w2.status = WorkflowStatus.RUNNING
        w2.worker_id = "dead-2"
        w2.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=5)
        db.commit()
        id1, id2 = w1.id, w2.id

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        gen1 = await advance_fencing_generation(raw_saver, str(id1))
        gen2 = await advance_fencing_generation(raw_saver, str(id2))
        for wid, gen in ((id1, gen1), (id2, gen2)):
            cp = empty_checkpoint()
            cp["id"] = f"ckpt-{wid}"
            await FencedCheckpointSaver(raw_saver, expected_generation=gen).aput(
                {"configurable": {"thread_id": str(wid), "checkpoint_ns": ""}},
                cp,
                {"source": "loop", "step": 0, "parents": {}},
                {},
            )

    worker_a = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        checkpoint_db_path=ckpt_path,
        worker_id="rec-a",
        lease_duration_seconds=30.0,
    )
    worker_b = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        checkpoint_db_path=ckpt_path,
        worker_id="rec-b",
        lease_duration_seconds=30.0,
    )
    worker_c = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        checkpoint_db_path=ckpt_path,
        worker_id="exec-c",
        lease_duration_seconds=30.0,
    )

    # Positive case: B takes over expired recovery from A, hits A's g->g+1 advance,
    # revalidates recovery ownership, retries g+1->g+2, and finalizes to PENDING.
    a_entered = asyncio.Event()
    a_release = asyncio.Event()
    b_entered = asyncio.Event()
    b_release = asyncio.Event()
    b_retried = False

    async def pause_a() -> None:
        a_entered.set()
        await a_release.wait()

    async def pause_b() -> None:
        b_entered.set()
        await b_release.wait()

    async def record_b_retry() -> None:
        nonlocal b_retried
        b_retried = True

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        task_a = asyncio.create_task(
            worker_a.recover_candidate(
                raw_saver,
                workflow_run_id=id1,
                expected_status=WorkflowStatus.RUNNING,
                expected_worker_id="dead-1",
                before_advance_generation=pause_a,
            )
        )
        await asyncio.wait_for(a_entered.wait(), timeout=2.0)

        # Expire A's recovery lease while A is paused before generation advance.
        with session_factory() as db:
            row = WorkflowRepository(db).get_by_id(id1)
            assert row is not None
            assert row.status == WorkflowStatus.RECOVERING
            assert row.worker_id == "rec-a"
            row.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()

        task_b = asyncio.create_task(
            worker_b.recover_candidate(
                raw_saver,
                workflow_run_id=id1,
                expected_status=WorkflowStatus.RECOVERING,
                expected_worker_id="rec-a",
                before_advance_generation=pause_b,
                before_retry_advance_generation=record_b_retry,
            )
        )
        await asyncio.wait_for(b_entered.wait(), timeout=2.0)

        # Resume A: A advances gen1 -> gen1 + 1, then fails to finalize because B owns recovery.
        a_release.set()
        assert await task_a is False
        assert await get_fencing_generation(raw_saver, str(id1)) == gen1 + 1

        with session_factory() as db:
            mid = WorkflowRepository(db).get_by_id(id1)
            assert mid is not None
            assert mid.status == WorkflowStatus.RECOVERING
            assert mid.worker_id == "rec-b"

        # Resume B: B hits mismatch, verifies recovery ownership, retries gen1+1 -> gen1+2.
        b_release.set()
        assert await task_b is True
        assert b_retried is True
        assert await get_fencing_generation(raw_saver, str(id1)) == gen1 + 2

        with session_factory() as db:
            recovered = WorkflowRepository(db).get_by_id(id1)
            assert recovered is not None
            assert recovered.status == WorkflowStatus.PENDING
            assert recovered.worker_id is None

        # Normal execution worker C claims PENDING workflow and writes checkpoint at gen1 + 3.
        assert worker_c.claim_next_pending() == id1
        gen_c = await advance_fencing_generation(raw_saver, str(id1))
        assert gen_c == gen1 + 3
        fenced_c = FencedCheckpointSaver(raw_saver, expected_generation=gen_c)
        cfg_c = {"configurable": {"thread_id": str(id1), "checkpoint_ns": ""}}
        ckpt_c = empty_checkpoint()
        ckpt_c["id"] = "z-ckpt-c-final"
        await fenced_c.aput(cfg_c, ckpt_c, {"source": "loop", "step": 1, "parents": {}}, {})  # type: ignore[arg-type]
        stored = await raw_saver.aget_tuple({"configurable": {"thread_id": str(id1)}})
        assert stored is not None
        assert stored.checkpoint["id"] == "z-ckpt-c-final"

    # Negative case: if B loses its recovery lease before retrying, B aborts without advancing.
    a2_entered = asyncio.Event()
    a2_release = asyncio.Event()
    b2_entered = asyncio.Event()
    b2_release = asyncio.Event()

    async def pause_a2() -> None:
        a2_entered.set()
        await a2_release.wait()

    async def pause_b2() -> None:
        b2_entered.set()
        await b2_release.wait()

    async def expire_b2_before_retry() -> None:
        with session_factory() as db:
            row2 = WorkflowRepository(db).get_by_id(id2)
            assert row2 is not None
            row2.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()

    async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as raw_saver:
        task_a2 = asyncio.create_task(
            worker_a.recover_candidate(
                raw_saver,
                workflow_run_id=id2,
                expected_status=WorkflowStatus.RUNNING,
                expected_worker_id="dead-2",
                before_advance_generation=pause_a2,
            )
        )
        await asyncio.wait_for(a2_entered.wait(), timeout=2.0)

        with session_factory() as db:
            row2 = WorkflowRepository(db).get_by_id(id2)
            assert row2 is not None
            row2.lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
            db.commit()

        task_b2 = asyncio.create_task(
            worker_b.recover_candidate(
                raw_saver,
                workflow_run_id=id2,
                expected_status=WorkflowStatus.RECOVERING,
                expected_worker_id="rec-a",
                before_advance_generation=pause_b2,
                before_retry_advance_generation=expire_b2_before_retry,
            )
        )
        await asyncio.wait_for(b2_entered.wait(), timeout=2.0)

        a2_release.set()
        assert await task_a2 is False
        assert await get_fencing_generation(raw_saver, str(id2)) == gen2 + 1

        b2_release.set()
        assert await task_b2 is False
        assert await get_fencing_generation(raw_saver, str(id2)) == gen2 + 1
