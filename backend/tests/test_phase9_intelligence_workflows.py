"""Phase 9 tests: intelligence-aware LangGraph workflow, opt-in regeneration, recovery, RBAC."""

import asyncio
import json
import uuid
from collections.abc import Generator
from pathlib import Path
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver
from sqlalchemy.orm import Session, sessionmaker

from app.agents.base import AgentExecutionContext
from app.core.config import Settings, get_settings
from app.database.base import Base
from app.database.models.auth import ProjectRole, SystemRole
from app.database.models.dataset_spec import DatasetSpecification
from app.database.session import create_db_engine, get_db
from app.llm import LLMProvider, LLMProviderName, LLMResponse, ModelRouter
from app.main import create_app
from app.registries import PromptRegistry, SchemaRegistry, TemplateRegistry
from app.storage import LocalStorage, StorageService, get_storage_service
from app.workflows import WorkflowGraphState, build_dataset_workflow_graph
from tests.auth_helpers import authenticate_client_as_admin
from worker import WorkflowWorker, get_workflow_worker


class _Phase9StubProvider(LLMProvider):
    """Offline stub LLM provider for deterministic Phase 9 workflow graph tests."""

    provider_name = LLMProviderName.OLLAMA

    def __init__(self, responses: list[dict[str, Any]] | None = None) -> None:
        self._responses = list(responses or [])
        self.calls = 0

    async def generate(self, request: Any) -> LLMResponse:
        raise NotImplementedError

    async def generate_structured(self, request: Any) -> LLMResponse:
        self.calls += 1
        payload = self._responses.pop(0) if self._responses else {}
        return LLMResponse(
            provider=LLMProviderName.OLLAMA,
            model="test-local-model",
            content=json.dumps(payload),
            parsed_json=payload,
            duration_ms=1.0,
        )

    async def health_check(self) -> dict[str, Any]:
        return {"available": True}

    async def get_available_models(self) -> list[Any]:
        return []


def _make_context(
    tmp_path: Path, provider: LLMProvider | None = None
) -> tuple[AgentExecutionContext, StorageService, Settings]:
    repo_root = Path(__file__).resolve().parents[2]
    settings = Settings(
        adb_workspace_root=tmp_path,
        projects_dir="projects",
        prompts_dir=str(repo_root / "prompts"),
        schemas_dir=str(repo_root / "schemas"),
        dataset_templates_dir=str(repo_root / "dataset_templates"),
        default_local_model="test-local-model",
        paid_api_enabled=False,
        monthly_api_budget=0.0,
    )
    storage = StorageService(LocalStorage(settings.resolved_projects_dir))
    providers = {LLMProviderName.OLLAMA: provider} if provider is not None else {}
    router = ModelRouter(settings=settings, providers=providers)
    schema_reg = SchemaRegistry(settings.resolved_schemas_dir)
    ctx = AgentExecutionContext(
        model_router=router,
        prompt_registry=PromptRegistry(settings.resolved_prompts_dir),
        schema_registry=schema_reg,
        template_registry=TemplateRegistry(settings.resolved_templates_dir, schema_reg),
        storage_service=storage,
    )
    return ctx, storage, settings


def _base_state(
    *,
    enable_targeted_regeneration: bool = False,
    target_size: int | None = 4,
    taxonomy: dict[str, Any] | None = None,
    schema_def: dict[str, Any] | None = None,
    acceptance_criteria: dict[str, Any] | None = None,
    max_regeneration_attempts: int = 2,
) -> WorkflowGraphState:
    return {
        "workflow_run_id": str(uuid.uuid4()),
        "project_id": str(uuid.uuid4()),
        "project_slug": "phase9-proj",
        "project_name": "Phase9Proj",
        "specification_id": str(uuid.uuid4()),
        "dataset_name": "Support QA",
        "dataset_type": "qa",
        "description": "Customer support question answer dataset for Phase 9 testing.",
        "target_size": target_size,
        "schema_id": "qa-pairs",
        "schema_version": "v1",
        "batch_size": 2,
        "enable_targeted_regeneration": enable_targeted_regeneration,
        "max_regeneration_attempts": max_regeneration_attempts,
        "regeneration_attempts": 0,
        "regeneration_outcomes": [],
        "intelligence_reports_history": [],
        "spec_schema_definition": schema_def or {"schema_id": "qa-pairs", "schema_version": "v1"},
        "spec_taxonomy": taxonomy or {"classes": ["billing", "cancellation"]},
        "spec_language_requirements": {"primary_language": "en"},
        "spec_quality_requirements": {},
        "spec_acceptance_criteria": acceptance_criteria or {},
        "status": "running",
        "revision_count": 0,
        "max_revisions": 1,
        "max_retries": 0,
        "cancellation_requested": False,
        "warnings": [],
        "errors": [],
        "transitions": [],
    }


def test_spec_diagnostics_blocks_generation_and_preserves_clarification(
    tmp_path: Path,
) -> None:
    """Blocking spec diagnostics halt before researcher/synthesizer; planner clarification works."""
    stub = _Phase9StubProvider(
        responses=[
            {
                "dataset_goal": "Support QA",
                "recommended_schema_id": "qa-pairs",
                "recommended_schema_version": "v1",
                "task_list": ["research", "synthesize"],
                "clarification_needed": False,
                "clarification_questions": [],
            }
        ]
    )
    ctx, _, _ = _make_context(tmp_path / "diag", provider=stub)
    graph = build_dataset_workflow_graph(context=ctx)

    # Contradictory acceptance_criteria.min_records > target_size -> blocked at spec_diagnostics
    bad_state = _base_state(target_size=4, acceptance_criteria={"min_records": 20})
    out = asyncio.run(graph.ainvoke(bad_state))  # type: ignore[arg-type]
    assert out["status"] == "failed"
    assert out["current_stage"] == "spec_diagnostics"
    assert out["spec_diagnostics_result"]["valid_for_generation"] is False
    assert out.get("research") is None
    assert not out.get("candidate_records")
    # Only planner ran (1 LLM call); researcher/synthesizer were never called
    assert stub.calls == 1

    # Missing target_size still pauses at planner for clarification
    clarify_state = _base_state(target_size=None)
    out_clarify = asyncio.run(graph.ainvoke(clarify_state))  # type: ignore[arg-type]
    assert out_clarify["status"] == "waiting_for_input"
    assert out_clarify["current_stage"] == "planner"


def test_automatic_analysis_with_regeneration_disabled_by_default(tmp_path: Path) -> None:
    """Analysis runs automatically; default-off regeneration never invokes TargetedRegenerator."""
    stub = _Phase9StubProvider(
        responses=[
            # 1: Planner
            {
                "dataset_goal": "Support QA",
                "recommended_schema_id": "qa-pairs",
                "recommended_schema_version": "v1",
                "task_list": ["research", "synthesize"],
                "clarification_needed": False,
                "clarification_questions": [],
            },
            # 2: Researcher
            {
                "domain_summary": "Support QA domain",
                "recommended_sources": [],
                "key_concepts": ["billing"],
            },
            # 3: Synthesizer (only billing, missing cancellation!)
            {
                "records": [
                    {
                        "record_id": "r-1",
                        "question": "Where is my billing invoice?",
                        "answer": "Check your Invoices tab.",
                        "category": "billing",
                        "origin": "synthetic",
                    },
                    {
                        "record_id": "r-2",
                        "question": "How do I update my billing card?",
                        "answer": "Open Payment Methods.",
                        "category": "billing",
                        "origin": "synthetic",
                    },
                ]
            },
            # 4: Reviewer
            {
                "review_status": "passed",
                "summary": "Looks good structurally.",
                "findings": [],
                "recommendations": [],
            },
        ]
    )
    ctx, _, _ = _make_context(tmp_path / "auto_off", provider=stub)
    graph = build_dataset_workflow_graph(context=ctx)
    state = _base_state(enable_targeted_regeneration=False, target_size=2)

    with patch("app.workflows.graph.TargetedRegenerator.regenerate") as mock_regen:
        out = asyncio.run(graph.ainvoke(state))  # type: ignore[arg-type]
        mock_regen.assert_not_called()

    assert out["status"] in ("completed", "completed_with_warnings")
    assert out["intelligence_report"] is not None
    assert out["intelligence_report"]["report_version"] == 1
    assert out["regeneration_attempts"] == 0
    assert "missing:cancellation" in out["remaining_deficiencies"]
    assert out["intelligence_status"] == "passed_with_warnings"


def test_opt_in_targeted_regeneration_revalidates_preserves_and_bounds_attempts(
    tmp_path: Path,
) -> None:
    """Opt-in regeneration targets missing categories, preserves accepted records, & re-analyzes."""
    stub = _Phase9StubProvider(
        responses=[
            # 1: Planner
            {
                "dataset_goal": "Support QA",
                "recommended_schema_id": "qa-pairs",
                "recommended_schema_version": "v1",
                "task_list": ["research", "synthesize"],
                "clarification_needed": False,
                "clarification_questions": [],
            },
            # 2: Researcher
            {
                "domain_summary": "Support QA domain",
                "recommended_sources": [],
                "key_concepts": ["billing", "cancellation"],
            },
            # 3: Initial Synthesizer (only billing)
            {
                "records": [
                    {
                        "record_id": "orig-1",
                        "question": "Where is my billing invoice?",
                        "answer": "Check your Invoices tab.",
                        "category": "billing",
                        "origin": "synthetic",
                    }
                ]
            },
            # 4: TargetedRegenerator -> Synthesizer (returns cancellation!)
            {
                "records": [
                    {
                        "record_id": "regen-1",
                        "question": "How do I cancel my subscription?",
                        "answer": "Click Cancel Plan in billing.",
                        "category": "cancellation",
                        "origin": "synthetic",
                    }
                ]
            },
            # 5: Reviewer
            {
                "review_status": "passed",
                "summary": "Balanced after targeted regeneration.",
                "findings": [],
                "recommendations": [],
            },
        ]
    )
    ctx, _, _ = _make_context(tmp_path / "opt_in", provider=stub)
    graph = build_dataset_workflow_graph(context=ctx)
    state = _base_state(
        enable_targeted_regeneration=True,
        target_size=1,
        max_regeneration_attempts=2,
    )

    out = asyncio.run(graph.ainvoke(state))  # type: ignore[arg-type]
    assert out["status"] in ("completed", "completed_with_warnings")
    assert out["regeneration_attempts"] == 1
    assert len(out["regeneration_outcomes"]) == 1
    assert out["regeneration_outcomes"][0]["existing_accepted_preserved"] == 1
    assert out["regeneration_outcomes"][0]["newly_accepted_count"] == 1
    # Re-analysis ran after curator + validator
    assert len(out["intelligence_reports_history"]) == 2
    assert out["intelligence_status"] == "passed"
    assert out["remaining_deficiencies"] == []
    # Both original and regenerated records preserved
    record_ids = {r["record_id"] for r in out["curated_records"]}
    assert {"orig-1", "regen-1"} <= record_ids


def test_no_deficiency_does_not_regenerate_and_checkpoint_recovery_preserves_state(
    tmp_path: Path,
) -> None:
    """No-deficiency skips regeneration; checkpoint recovery preserves opt-in & attempt counts."""
    stub = _Phase9StubProvider(
        responses=[
            {
                "dataset_goal": "Support QA",
                "recommended_schema_id": "qa-pairs",
                "recommended_schema_version": "v1",
                "task_list": ["research", "synthesize"],
                "clarification_needed": False,
                "clarification_questions": [],
            },
            {"domain_summary": "Support QA", "recommended_sources": [], "key_concepts": []},
            {
                "records": [
                    {
                        "record_id": "b-1",
                        "question": "Where is my billing invoice?",
                        "answer": "Invoices tab.",
                        "category": "billing",
                        "origin": "synthetic",
                    },
                    {
                        "record_id": "c-1",
                        "question": "How do I cancel my plan?",
                        "answer": "Cancel button.",
                        "category": "cancellation",
                        "origin": "synthetic",
                    },
                ]
            },
            {
                "review_status": "passed",
                "summary": "Balanced.",
                "findings": [],
                "recommendations": [],
            },
        ]
    )
    ctx, _, _ = _make_context(tmp_path / "nodef", provider=stub)

    async def _run_checkpointed() -> tuple[dict[str, Any], dict[str, Any]]:
        ckpt_path = tmp_path / "nodef" / "ckpt.sqlite"
        ckpt_path.parent.mkdir(parents=True, exist_ok=True)
        async with AsyncSqliteSaver.from_conn_string(str(ckpt_path)) as saver:
            graph = build_dataset_workflow_graph(context=ctx, checkpointer=saver)
            state = _base_state(enable_targeted_regeneration=True, target_size=2)
            cfg: dict[str, Any] = {"configurable": {"thread_id": state["workflow_run_id"]}}
            res = dict(await graph.ainvoke(state, config=cfg))  # type: ignore[arg-type]
            snap = await graph.aget_state(cfg)  # type: ignore[arg-type]
            return res, dict(snap.values)

    with patch("app.workflows.graph.TargetedRegenerator.regenerate") as mock_regen:
        out, saved_values = asyncio.run(_run_checkpointed())
        mock_regen.assert_not_called()

    assert out["regeneration_attempts"] == 0
    assert out["intelligence_status"] == "passed"
    assert saved_values["enable_targeted_regeneration"] is True
    assert saved_values["intelligence_status"] == "passed"


def test_workflow_api_default_off_opt_in_rbac_and_cancellation(tmp_path: Path) -> None:
    """Workflow API defaults enable_targeted_regeneration=False, persists opt-in, enforces RBAC."""
    db_path = tmp_path / "wf_api.db"
    engine = create_db_engine(f"sqlite:///{db_path}")
    Base.metadata.create_all(bind=engine)
    sf = sessionmaker(autocommit=False, autoflush=False, bind=engine, expire_on_commit=False)

    repo_root = Path(__file__).resolve().parents[2]
    settings = Settings(
        adb_workspace_root=tmp_path,
        projects_dir="projects",
        prompts_dir=str(repo_root / "prompts"),
        schemas_dir=str(repo_root / "schemas"),
        dataset_templates_dir=str(repo_root / "dataset_templates"),
        database_url=f"sqlite:///{db_path}",
        rate_limit_enabled=False,
    )
    storage = StorageService(LocalStorage(settings.resolved_projects_dir))
    worker = WorkflowWorker(settings=settings, session_factory=sf, enable_polling=False)
    app = create_app(worker=worker)

    def _override_db() -> Generator[Session, None, None]:
        db = sf()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage_service] = lambda: storage
    app.dependency_overrides[get_workflow_worker] = lambda: worker

    with TestClient(app) as client:
        authenticate_client_as_admin(client, sf)
        proj = client.post("/api/v1/projects", json={"name": "WF9Proj", "category": "qa"}).json()
        pid = uuid.UUID(proj["id"])
        with sf() as db:
            spec1 = DatasetSpecification(
                project_id=pid,
                version=1,
                dataset_name="Spec1",
                dataset_type="qa",
                description="Spec 1 description for Phase 9 API test.",
                target_size=4,
                schema_definition={"schema_id": "qa-pairs", "schema_version": "v1"},
            )
            spec2 = DatasetSpecification(
                project_id=pid,
                version=2,
                dataset_name="Spec2",
                dataset_type="qa",
                description="Spec 2 description for Phase 9 API test.",
                target_size=4,
                schema_definition={"schema_id": "qa-pairs", "schema_version": "v1"},
            )
            db.add_all([spec1, spec2])
            db.commit()
            s1_id, s2_id = str(spec1.id), str(spec2.id)

        # Default-off when enable_targeted_regeneration is omitted
        r_default = client.post(
            f"/api/v1/projects/{pid}/workflows",
            json={"specification_id": s1_id},
        )
        assert r_default.status_code == 202
        assert r_default.json()["enable_targeted_regeneration"] is False

        # Explicit opt-in persisted on new workflow
        r_optin = client.post(
            f"/api/v1/projects/{pid}/workflows",
            json={"specification_id": s2_id, "enable_targeted_regeneration": True},
        )
        assert r_optin.status_code == 202
        assert r_optin.json()["enable_targeted_regeneration"] is True

        # Reviewer denied from starting workflow with opt-in
        r_rev = client.post(
            "/api/v1/auth/users",
            json={
                "username": "rev9",
                "email": "rev9@example.com",
                "password": "Password123!",
                "system_role": SystemRole.USER.value,
            },
        )
        assert r_rev.status_code == 201
        rev_id = r_rev.json()["id"]
        assert (
            client.post(
                f"/api/v1/projects/{pid}/memberships",
                json={"user_id": rev_id, "role": ProjectRole.REVIEWER.value},
            ).status_code
            == 201
        )
        r_login = client.post(
            "/api/v1/auth/login",
            json={"identifier": "rev9", "password": "Password123!"},
        )
        client.headers["X-CSRF-Token"] = r_login.json()["csrf_token"]
        r_denied = client.post(
            f"/api/v1/projects/{pid}/workflows",
            json={"specification_id": s1_id, "enable_targeted_regeneration": True},
        )
        assert r_denied.status_code == 403
        assert client.get(f"/api/v1/projects/{pid}/workflows").status_code == 200

    # Cancellation respected at new node boundaries
    ctx, _, _ = _make_context(tmp_path / "cancel")
    cancelled_graph = build_dataset_workflow_graph(context=ctx, check_cancel=lambda: True)
    c_out = asyncio.run(cancelled_graph.ainvoke(_base_state(enable_targeted_regeneration=True)))  # type: ignore[arg-type]
    assert c_out["status"] == "cancelled"


def test_crash_safe_regeneration_reservation_and_recovery_reconciliation(
    tmp_path: Path,
) -> None:
    """Durable attempt reservation prevents duplicate synthesizer runs on crash/recovery."""
    from app.storage import workflow_artifact_prefix

    async def _scenario_interrupted_running() -> tuple[dict[str, Any], int]:
        stub = _Phase9StubProvider(
            responses=[
                {
                    "dataset_goal": "Support QA",
                    "recommended_schema_id": "qa-pairs",
                    "recommended_schema_version": "v1",
                    "task_list": ["research", "synthesize"],
                    "clarification_needed": False,
                    "clarification_questions": [],
                },
                {"domain_summary": "QA", "recommended_sources": [], "key_concepts": []},
                {
                    "records": [
                        {
                            "record_id": "orig-1",
                            "question": "Where is my billing invoice?",
                            "answer": "Invoices tab.",
                            "category": "billing",
                            "origin": "synthetic",
                        }
                    ]
                },
                {"review_status": "passed", "summary": "OK", "findings": [], "recommendations": []},
            ]
        )
        ctx, storage, _ = _make_context(tmp_path / "interrupted", provider=stub)
        storage.create_project_workspace("phase9-proj")
        ckpt = tmp_path / "interrupted" / "ckpt.sqlite"
        ckpt.parent.mkdir(parents=True, exist_ok=True)
        async with AsyncSqliteSaver.from_conn_string(str(ckpt)) as saver:
            graph = build_dataset_workflow_graph(context=ctx, checkpointer=saver)
            state = _base_state(
        enable_targeted_regeneration=True,
        target_size=1,
        max_regeneration_attempts=2,
    )
            cfg: dict[str, Any] = {"configurable": {"thread_id": state["workflow_run_id"]}}
            # Interrupt right before targeted_regeneration runs
            await graph.ainvoke(
                state,  # type: ignore[arg-type]
                config=cfg,  # type: ignore[arg-type]
                interrupt_before=["targeted_regeneration"],
            )
            calls_before_crash = stub.calls
            # Simulate crash after durable reservation ('running') was written before synthesis
            prefix = workflow_artifact_prefix(state["workflow_run_id"])
            res_path = f"{prefix}04_intelligence/regeneration_attempts/attempt_1.json"
            storage.save_file(
                "phase9-proj",
                res_path,
                json.dumps(
                    {
                        "idempotency_key": f"{state['workflow_run_id']}:regen:attempt:1",
                        "workflow_run_id": state["workflow_run_id"],
                        "attempt_number": 1,
                        "status": "running",
                        "target_categories": ["cancellation"],
                    }
                ),
                overwrite=True,
            )
            resumed = dict(await graph.ainvoke(None, config=cfg))  # type: ignore[arg-type]
            # Synthesizer was NOT called again (only 3 calls before pause + 1 reviewer call = 4)
            assert stub.calls == calls_before_crash + 1
            return resumed, calls_before_crash

    res_int, _ = asyncio.run(_scenario_interrupted_running())
    assert res_int["regeneration_attempts"] == 1
    assert res_int["intelligence_status"] == "regeneration_interrupted"
    assert res_int["regeneration_outcomes"][0]["status"] == "failed"
    assert len(res_int["curated_records"]) == 1

    async def _scenario_completed_before_checkpoint() -> tuple[dict[str, Any], int]:
        stub = _Phase9StubProvider(
            responses=[
                {
                    "dataset_goal": "Support QA",
                    "recommended_schema_id": "qa-pairs",
                    "recommended_schema_version": "v1",
                    "task_list": ["research", "synthesize"],
                    "clarification_needed": False,
                    "clarification_questions": [],
                },
                {"domain_summary": "QA", "recommended_sources": [], "key_concepts": []},
                {
                    "records": [
                        {
                            "record_id": "orig-1",
                            "question": "Where is my billing invoice?",
                            "answer": "Invoices tab.",
                            "category": "billing",
                            "origin": "synthetic",
                        }
                    ]
                },
                {"review_status": "passed", "summary": "OK", "findings": [], "recommendations": []},
            ]
        )
        ctx, storage, _ = _make_context(tmp_path / "completed_crash", provider=stub)
        storage.create_project_workspace("phase9-proj")
        ckpt = tmp_path / "completed_crash" / "ckpt.sqlite"
        ckpt.parent.mkdir(parents=True, exist_ok=True)
        async with AsyncSqliteSaver.from_conn_string(str(ckpt)) as saver:
            graph = build_dataset_workflow_graph(context=ctx, checkpointer=saver)
            state = _base_state(
        enable_targeted_regeneration=True,
        target_size=1,
        max_regeneration_attempts=2,
    )
            cfg: dict[str, Any] = {"configurable": {"thread_id": state["workflow_run_id"]}}
            await graph.ainvoke(
                state,  # type: ignore[arg-type]
                config=cfg,  # type: ignore[arg-type]
                interrupt_before=["targeted_regeneration"],
            )
            calls_before = stub.calls
            prefix = workflow_artifact_prefix(state["workflow_run_id"])
            rec_path = f"{prefix}03_generation/targeted_regen_attempt_1.jsonl"
            restored = [
                {
                    "record_id": "orig-1",
                    "question": "Where is my billing invoice?",
                    "answer": "Invoices tab.",
                    "category": "billing",
                    "origin": "synthetic",
                },
                {
                    "record_id": "regen-1",
                    "question": "How do I cancel my subscription?",
                    "answer": "Click Cancel Plan.",
                    "category": "cancellation",
                    "origin": "synthetic",
                },
            ]
            storage.save_file(
                "phase9-proj",
                rec_path,
                "\n".join(json.dumps(r) for r in restored) + "\n",
                overwrite=True,
            )
            storage.save_file(
                "phase9-proj",
                f"{prefix}04_intelligence/regeneration_attempts/attempt_1.json",
                json.dumps(
                    {
                        "idempotency_key": f"{state['workflow_run_id']}:regen:attempt:1",
                        "workflow_run_id": state["workflow_run_id"],
                        "attempt_number": 1,
                        "status": "completed",
                        "resulting_records_path": rec_path,
                        "outcome": {
                            "regeneration_id": "regen-completed-1",
                            "reason": "Crash after completion",
                            "target_categories": ["cancellation"],
                            "max_attempts": 1,
                            "attempts_executed": 1,
                            "existing_accepted_preserved": 1,
                            "newly_accepted_count": 1,
                            "total_rejected_count": 0,
                            "resulting_record_count": 2,
                            "status": "succeeded",
                            "attempts": [],
                            "executed_at": "2026-12-03T00:00:00+00:00",
                        },
                    }
                ),
                overwrite=True,
            )
            resumed = dict(await graph.ainvoke(None, config=cfg))  # type: ignore[arg-type]
            # Synthesizer was NOT re-invoked (only reviewer ran after reconciliation)
            assert stub.calls == calls_before + 1
            return resumed, calls_before

    res_comp, _ = asyncio.run(_scenario_completed_before_checkpoint())
    assert res_comp["regeneration_attempts"] == 1
    assert res_comp["intelligence_status"] == "passed"
    assert {r["record_id"] for r in res_comp["curated_records"]} == {"orig-1", "regen-1"}


def test_shared_phase8_service_reuse_tabular_and_actionable_eligibility(
    tmp_path: Path,
) -> None:
    """Graph reuses DatasetIntelligenceService; unrelated error findings do not regenerate."""
    from app.intelligence import DatasetIntelligenceService

    # 1) Unrelated error finding ([TODO] placeholder) with all classes covered -> NO regeneration
    stub_unrelated = _Phase9StubProvider(
        responses=[
            {
                "dataset_goal": "Support QA",
                "recommended_schema_id": "qa-pairs",
                "recommended_schema_version": "v1",
                "task_list": ["research", "synthesize"],
                "clarification_needed": False,
                "clarification_questions": [],
            },
            {"domain_summary": "QA", "recommended_sources": [], "key_concepts": []},
            {
                "records": [
                    {
                        "record_id": "b-1",
                        "question": "Where is my billing invoice [TODO]?",
                        "answer": "Invoices tab.",
                        "category": "billing",
                        "origin": "synthetic",
                    },
                    {
                        "record_id": "c-1",
                        "question": "How do I cancel my plan?",
                        "answer": "Cancel button.",
                        "category": "cancellation",
                        "origin": "synthetic",
                    },
                ]
            },
            {"review_status": "passed", "summary": "OK", "findings": [], "recommendations": []},
        ]
    )
    ctx_u, storage_u, _ = _make_context(tmp_path / "unrelated", provider=stub_unrelated)
    storage_u.create_project_workspace("phase9-proj")
    graph_u = build_dataset_workflow_graph(context=ctx_u)

    orig_analyze = DatasetIntelligenceService.analyze_in_memory
    orig_diag = DatasetIntelligenceService.run_spec_diagnostics_for_spec
    with (
        patch.object(
            DatasetIntelligenceService,
            "analyze_in_memory",
            autospec=True,
            side_effect=orig_analyze,
        ) as spy_analyze,
        patch.object(
            DatasetIntelligenceService,
            "run_spec_diagnostics_for_spec",
            autospec=True,
            side_effect=orig_diag,
        ) as spy_diag,
        patch("app.workflows.graph.TargetedRegenerator.regenerate") as mock_regen,
    ):
        out_u = asyncio.run(
            graph_u.ainvoke(
                _base_state(enable_targeted_regeneration=True, target_size=2)  # type: ignore[arg-type]
            )
        )
        spy_diag.assert_called_once()
        spy_analyze.assert_called_once()
        mock_regen.assert_not_called()

    assert "text_malformed_or_missing_fields" in out_u["remaining_deficiencies"]
    assert out_u["regeneration_attempts"] == 0
    assert out_u["intelligence_report"]["text_summary"] is not None

    # 2) Tabular dataset uses shared DatasetIntelligenceService and produces tabular_summary
    stub_tab = _Phase9StubProvider(
        responses=[
            {
                "dataset_goal": "Tabular metrics",
                "recommended_schema_id": "qa-pairs",
                "recommended_schema_version": "v1",
                "task_list": ["research", "synthesize"],
                "clarification_needed": False,
                "clarification_questions": [],
            },
            {"domain_summary": "Tabular", "recommended_sources": [], "key_concepts": []},
            {
                "records": [
                    {"record_id": "t-1", "age": 25, "segment": "gold", "origin": "synthetic"},
                    {"record_id": "t-2", "age": 35, "segment": "silver", "origin": "synthetic"},
                ]
            },
            {"review_status": "passed", "summary": "OK", "findings": [], "recommendations": []},
        ]
    )
    ctx_t, storage_t, _ = _make_context(tmp_path / "tabular", provider=stub_tab)
    storage_t.create_project_workspace("phase9-proj")
    tab_state = _base_state(
        enable_targeted_regeneration=True,
        target_size=2,
        taxonomy={"classes": ["gold", "silver"], "label_field": "segment"},
        schema_def={
            "modality": "tabular",
            "fields": [
                {"name": "record_id", "field_type": "string", "required": True},
                {"name": "age", "field_type": "integer", "required": True},
                {"name": "segment", "field_type": "string", "required": True},
                {"name": "origin", "field_type": "string", "required": True},
            ],
        },
    )
    tab_state["dataset_type"] = "tabular"
    # Note: validator_node requires a registered schema_id; use DatasetIntelligenceService directly
    # for tabular schema-free or verify tabular analyze_in_memory via intelligence_analysis_node:
    from app.database.models.dataset_spec import DatasetSpecification

    tab_spec = DatasetSpecification(
        id=uuid.uuid4(),
        project_id=uuid.uuid4(),
        version=1,
        dataset_name="TabMetrics",
        dataset_type="tabular",
        description="Tabular dataset test",
        target_size=2,
        schema_definition=tab_state["spec_schema_definition"],
        taxonomy=tab_state["spec_taxonomy"],
    )
    tab_rep = DatasetIntelligenceService(storage=storage_t).analyze_in_memory(
        spec=tab_spec,
        records=[{"record_id": "t-1", "age": 25, "segment": "gold"}],
        project_slug="phase9-proj",
        workflow_run_id=tab_state["workflow_run_id"],
        persist=True,
    )
    assert tab_rep.modality == "tabular"
    assert tab_rep.tabular_summary is not None
    assert tab_rep.coverage_analysis.missing_categories == ["silver"]
    assert len(storage_t.list_files("phase9-proj")) >= 1


def test_fail_closed_reservation_handling_all_error_modes(tmp_path: Path) -> None:
    """Verify every uncertain/failing reservation state fails closed without synthesis."""
    from app.intelligence import RegenerationAttemptRecord, RegenerationOutcome
    from app.storage import StoragePermissionError, workflow_artifact_prefix

    def _run_responses() -> list[dict[str, Any]]:
        return [
            {
                "dataset_goal": "Support QA",
                "recommended_schema_id": "qa-pairs",
                "recommended_schema_version": "v1",
                "task_list": ["research", "synthesize"],
                "clarification_needed": False,
                "clarification_questions": [],
            },
            {"domain_summary": "QA", "recommended_sources": [], "key_concepts": []},
            {
                "records": [
                    {
                        "record_id": "b-1",
                        "question": "Where is my billing invoice?",
                        "answer": "Invoices tab.",
                        "category": "billing",
                        "origin": "synthetic",
                    }
                ]
            },
            {"review_status": "passed", "summary": "OK", "findings": [], "recommendations": []},
        ]

    # 1. Genuinely missing reservation allows first-time attempt ONLY after durable persistence
    stub_ok = _Phase9StubProvider(responses=_run_responses())
    ctx_ok, storage_ok, _ = _make_context(tmp_path / "missing_ok", provider=stub_ok)
    storage_ok.create_project_workspace("phase9-proj")
    graph_ok = build_dataset_workflow_graph(context=ctx_ok)
    state_ok = _base_state(enable_targeted_regeneration=True, target_size=2)
    wf_ok = state_ok["workflow_run_id"]
    res_path_ok = (
        f"{workflow_artifact_prefix(wf_ok)}04_intelligence/regeneration_attempts/attempt_1.json"
    )

    async def _fake_regen_checking_reservation(
        self: Any,
        *,
        spec: Any,
        existing_records: list[dict[str, Any]],
        request: Any,
        context: Any,
    ) -> tuple[list[dict[str, Any]], RegenerationOutcome]:
        persisted = json.loads(storage_ok.read_file("phase9-proj", res_path_ok).decode("utf-8"))
        assert persisted["status"] == "running"
        assert persisted["idempotency_key"] == f"{wf_ok}:regen:attempt:1"
        new_rec = {
            "record_id": "c-1",
            "question": "How do I cancel?",
            "answer": "Cancel button.",
            "category": "cancellation",
            "origin": "synthetic",
        }
        out = RegenerationOutcome(
            regeneration_id="regen-ok",
            reason=request.reason,
            target_categories=request.target_categories,
            max_attempts=1,
            attempts_executed=1,
            existing_accepted_preserved=len(existing_records),
            newly_accepted_count=1,
            total_rejected_count=0,
            resulting_record_count=len(existing_records) + 1,
            status="succeeded",
            attempts=[
                RegenerationAttemptRecord(
                    attempt=1,
                    target_categories=request.target_categories,
                    generated_count=1,
                    validated_accepted_count=1,
                    rejected_count=0,
                    status="succeeded",
                )
            ],
            executed_at="2026-12-05T00:00:00+00:00",
        )
        return [*existing_records, new_rec], out

    with patch(
        "app.workflows.graph.TargetedRegenerator.regenerate",
        autospec=True,
        side_effect=_fake_regen_checking_reservation,
    ) as spy_regen:
        out_ok = asyncio.run(graph_ok.ainvoke(state_ok))  # type: ignore[arg-type]
        spy_regen.assert_called_once()
    final_res_ok = json.loads(storage_ok.read_file("phase9-proj", res_path_ok).decode("utf-8"))
    assert final_res_ok["status"] == "completed"
    assert out_ok["regeneration_attempts"] == 1

    # 2. Missing storage prevents synthesis
    stub_nostore = _Phase9StubProvider(responses=_run_responses())
    ctx_nostore, _, _ = _make_context(tmp_path / "nostore", provider=stub_nostore)
    ctx_nostore.storage_service = None
    graph_nostore = build_dataset_workflow_graph(context=ctx_nostore)
    with patch("app.workflows.graph.TargetedRegenerator.regenerate") as mock_regen:
        out_nostore = asyncio.run(
            graph_nostore.ainvoke(
                _base_state(enable_targeted_regeneration=True, target_size=2)  # type: ignore[arg-type]
            )
        )
        mock_regen.assert_not_called()
    assert out_nostore["regeneration_outcomes"][0]["status"] == "failed"
    assert any("storage" in w.lower() for w in out_nostore["warnings"])

    # 3. Missing project slug prevents synthesis
    from app.intelligence import DatasetIntelligenceService

    stub_noslug = _Phase9StubProvider(responses=_run_responses())
    ctx_noslug, storage_noslug, _ = _make_context(tmp_path / "noslug", provider=stub_noslug)
    storage_noslug.create_project_workspace("phase9-proj")
    graph_noslug = build_dataset_workflow_graph(context=ctx_noslug)
    state_noslug = _base_state(enable_targeted_regeneration=True, target_size=2)
    state_noslug["project_slug"] = ""
    state_noslug["curated_records"] = [
        {
            "record_id": "b-1",
            "question": "Where is my billing invoice?",
            "answer": "Invoices tab.",
            "category": "billing",
            "origin": "synthetic",
        }
    ]
    noslug_spec = DatasetSpecification(
        id=uuid.UUID(state_noslug["specification_id"]),
        project_id=uuid.UUID(state_noslug["project_id"]),
        version=1,
        dataset_name="Support QA",
        dataset_type="qa",
        description="Support QA",
        target_size=2,
        schema_definition=state_noslug["spec_schema_definition"],
        taxonomy=state_noslug["spec_taxonomy"],
    )
    noslug_rep = DatasetIntelligenceService().analyze_in_memory(
        spec=noslug_spec,
        records=state_noslug["curated_records"],
        persist=False,
    )
    state_noslug["intelligence_report"] = noslug_rep.model_dump()
    with patch("app.workflows.graph.TargetedRegenerator.regenerate") as mock_regen:
        out_noslug = asyncio.run(
            graph_noslug.nodes["targeted_regeneration"].ainvoke(state_noslug)  # type: ignore[arg-type]
        )
        mock_regen.assert_not_called()
    assert out_noslug["intelligence_status"] == "regeneration_interrupted"
    assert out_noslug["regeneration_outcomes"][0]["status"] == "failed"
    assert any("project slug" in w.lower() for w in out_noslug["warnings"])

    # Helper for pre-seeded reservation file scenarios (4, 5, 6)
    def _run_with_preseeded_reservation(
        subdir: str, raw_content: str
    ) -> tuple[dict[str, Any], StorageService, str]:
        stub = _Phase9StubProvider(responses=_run_responses())
        ctx, storage, _ = _make_context(tmp_path / subdir, provider=stub)
        storage.create_project_workspace("phase9-proj")
        state = _base_state(enable_targeted_regeneration=True, target_size=2)
        wf_id = state["workflow_run_id"]
        res_path = (
            f"{workflow_artifact_prefix(wf_id)}04_intelligence/regeneration_attempts/attempt_1.json"
        )
        storage.save_file("phase9-proj", res_path, raw_content, overwrite=True)
        graph = build_dataset_workflow_graph(context=ctx)
        with patch("app.workflows.graph.TargetedRegenerator.regenerate") as mock_regen:
            out = asyncio.run(graph.ainvoke(state))  # type: ignore[arg-type]
            mock_regen.assert_not_called()
        assert storage.read_file("phase9-proj", res_path).decode("utf-8") == raw_content
        assert out["regeneration_outcomes"][0]["status"] == "failed"
        return out, storage, res_path

    # 4. Corrupted reservation JSON prevents synthesis and is not overwritten
    out_corrupt, _, _ = _run_with_preseeded_reservation("corrupt_json", "{not-valid-json")
    assert any("corrupted" in w.lower() for w in out_corrupt["warnings"])

    # 5. Invalid reservation structure prevents synthesis and is not overwritten
    out_invalid, _, _ = _run_with_preseeded_reservation("invalid_struct", json.dumps(["bad"]))
    assert any("invalid" in w.lower() for w in out_invalid["warnings"])

    # 6. Mismatched idempotency key prevents synthesis and is not overwritten
    mismatched_payload = json.dumps(
        {
            "idempotency_key": "other-workflow:regen:attempt:1",
            "status": "completed",
            "outcome": {"regeneration_id": "other"},
        }
    )
    out_mismatch, _, _ = _run_with_preseeded_reservation("mismatch_key", mismatched_payload)
    assert any("mismatch" in w.lower() for w in out_mismatch["warnings"])

    # 7. Transient storage read failure prevents synthesis
    stub_read_err = _Phase9StubProvider(responses=_run_responses())
    ctx_rerr, storage_rerr, _ = _make_context(tmp_path / "read_err", provider=stub_read_err)
    storage_rerr.create_project_workspace("phase9-proj")
    state_rerr = _base_state(enable_targeted_regeneration=True, target_size=2)
    orig_read = storage_rerr.read_file

    def _failing_read(project_slug: str, relative_path: str) -> bytes:
        if "regeneration_attempts/attempt_" in relative_path:
            raise StoragePermissionError("transient read error")
        return orig_read(project_slug, relative_path)

    graph_rerr = build_dataset_workflow_graph(context=ctx_rerr)
    with (
        patch.object(storage_rerr, "read_file", side_effect=_failing_read),
        patch("app.workflows.graph.TargetedRegenerator.regenerate") as mock_regen,
    ):
        out_rerr = asyncio.run(graph_rerr.ainvoke(state_rerr))  # type: ignore[arg-type]
        mock_regen.assert_not_called()
    assert out_rerr["regeneration_outcomes"][0]["status"] == "failed"
    assert any("failed to read" in w.lower() for w in out_rerr["warnings"])

    # 8. Reservation write failure prevents synthesis
    stub_write_err = _Phase9StubProvider(responses=_run_responses())
    ctx_werr, storage_werr, _ = _make_context(tmp_path / "write_err", provider=stub_write_err)
    storage_werr.create_project_workspace("phase9-proj")
    state_werr = _base_state(enable_targeted_regeneration=True, target_size=2)
    orig_save = storage_werr.save_file

    def _failing_save(
        project_slug: str,
        relative_path: str,
        content: bytes | str,
        *,
        overwrite: bool = False,
    ) -> Any:
        if "regeneration_attempts/attempt_" in relative_path:
            raise StoragePermissionError("disk full or permission denied")
        return orig_save(project_slug, relative_path, content, overwrite=overwrite)

    graph_werr = build_dataset_workflow_graph(context=ctx_werr)
    with (
        patch.object(storage_werr, "save_file", side_effect=_failing_save),
        patch("app.workflows.graph.TargetedRegenerator.regenerate") as mock_regen,
    ):
        out_werr = asyncio.run(graph_werr.ainvoke(state_werr))  # type: ignore[arg-type]
        mock_regen.assert_not_called()
    assert out_werr["regeneration_outcomes"][0]["status"] == "failed"
    assert any(
        "failed to persist initial regeneration reservation" in w.lower()
        for w in out_werr["warnings"]
    )

    # 9. Real concurrent reservation creation race: read sees absent, then another writer wins
    stub_race = _Phase9StubProvider(responses=_run_responses())
    ctx_race, storage_race, _ = _make_context(tmp_path / "race", provider=stub_race)
    storage_race.create_project_workspace("phase9-proj")
    state_race = _base_state(enable_targeted_regeneration=True, target_size=2)
    wf_race = state_race["workflow_run_id"]
    res_path_race = (
        f"{workflow_artifact_prefix(wf_race)}04_intelligence/regeneration_attempts/attempt_1.json"
    )
    winning_payload = json.dumps({"idempotency_key": f"{wf_race}:regen:attempt:1", "owner": "win"})
    orig_race_read = storage_race.read_file

    def _racy_read(project_slug: str, relative_path: str) -> bytes:
        try:
            return orig_race_read(project_slug, relative_path)
        except Exception:
            if relative_path == res_path_race:
                # Simulate winning concurrent writer creating the file right after our read missed
                storage_race.save_file(
                    project_slug, relative_path, winning_payload, overwrite=False
                )
            raise

    graph_race = build_dataset_workflow_graph(context=ctx_race)
    with (
        patch.object(storage_race, "read_file", side_effect=_racy_read),
        patch("app.workflows.graph.TargetedRegenerator.regenerate") as mock_regen,
    ):
        out_race = asyncio.run(graph_race.ainvoke(state_race))  # type: ignore[arg-type]
        mock_regen.assert_not_called()
    assert out_race["regeneration_outcomes"][0]["status"] == "failed"
    assert any("concurrent regeneration reservation" in w.lower() for w in out_race["warnings"])
    assert orig_race_read("phase9-proj", res_path_race).decode("utf-8") == winning_payload
