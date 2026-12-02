"""LangGraph workflow orchestration and background worker tests."""

import json
import uuid
from pathlib import Path

import httpx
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
    )

    assert worker.enqueue(run_id) is True
    assert worker.enqueue(run_id) is False  # Duplicate prevented

    await worker.execute_workflow_run(run_id)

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
