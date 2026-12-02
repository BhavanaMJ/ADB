"""Unit tests for all eight ADB agents with deterministic mocked LLM responses."""

import json
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from app.agents import (
    CANONICAL_AGENT_ORDER,
    AgentExecutionContext,
    AgentExecutionStatus,
    create_agent_registry,
)
from app.agents.benchmarker.agent import BenchmarkerAgent, BenchmarkerInput
from app.agents.curator.agent import CuratorAgent, CuratorInput
from app.agents.exporter.agent import ExporterAgent, ExporterInput
from app.agents.planner.agent import PlannerAgent, PlannerInput
from app.agents.researcher.agent import ResearcherAgent, ResearcherInput
from app.agents.reviewer.agent import ReviewerAgent, ReviewerInput
from app.agents.synthesizer.agent import SynthesizerAgent, SynthesizerInput
from app.agents.validator.agent import ValidatorAgent, ValidatorInput
from app.core.config import Settings
from app.llm import LLMProviderName, ModelRouter, OllamaProvider
from app.registries import PromptRegistry, SchemaRegistry, TemplateRegistry
from app.storage import LocalStorage, StorageService


def _build_context(
    tmp_path: Path,
    payload: dict[str, object] | None = None,
    *,
    fail_http: bool = False,
    raw_content: str | None = None,
) -> AgentExecutionContext:
    settings = Settings(
        adb_workspace_root=Settings().adb_workspace_root,
        default_local_model="llama3.1:8b",
    )

    def handler(_request: httpx.Request) -> httpx.Response:
        if fail_http:
            return httpx.Response(503, json={"error": "unavailable"})
        content = raw_content if raw_content is not None else json.dumps(payload or {})
        return httpx.Response(
            200,
            json={
                "model": "llama3.1:8b",
                "message": {"content": content},
                "prompt_eval_count": 10,
                "eval_count": 12,
            },
        )

    ollama = OllamaProvider(
        default_model="llama3.1:8b",
        client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    router = ModelRouter(
        settings=settings,
        providers={LLMProviderName.OLLAMA: ollama},
    )
    # Route all LLM tasks to local mocked Ollama in tests
    from app.llm import TaskRoutingRule, TaskType

    for task in (TaskType.RESEARCH, TaskType.GENERATION, TaskType.CONTENT_REVIEW):
        router.registry.set_routing_rule(
            TaskRoutingRule(
                task_type=task,
                preferred_provider=LLMProviderName.OLLAMA,
                preferred_model="llama3.1:8b",
                fallback_provider=None,
            )
        )

    schema_reg = SchemaRegistry(settings.resolved_schemas_dir)
    return AgentExecutionContext(
        model_router=router,
        prompt_registry=PromptRegistry(settings.resolved_prompts_dir),
        schema_registry=schema_reg,
        template_registry=TemplateRegistry(settings.resolved_templates_dir, schema_reg),
        storage_service=StorageService(LocalStorage(tmp_path)),
    )


def test_all_eight_agents_registered() -> None:
    """All eight canonical agents instantiate via create_agent_registry()."""
    reg = create_agent_registry()
    assert list(reg.keys()) == list(CANONICAL_AGENT_ORDER)
    assert len(reg) == 8


async def test_planner_clarification_plan_and_failures(tmp_path: Path) -> None:
    """Planner detects missing specs, produces valid plans, and handles LLM failures."""
    agent = PlannerAgent()
    ctx = _build_context(
        tmp_path,
        {
            "needs_clarification": False,
            "recommended_schema_id": "qa-pairs",
            "recommended_template_id": "qa-pairs",
            "stages": [{"name": "research", "objective": "gather", "expected_output": "report"}],
        },
    )

    # Missing target_size -> NEEDS_CLARIFICATION
    clarify = await agent.run(
        PlannerInput(
            project_name="P",
            dataset_name="D",
            dataset_type="qa-pairs",
            description="Valid description",
            target_size=None,
        ),
        ctx,
    )
    assert clarify.status == AgentExecutionStatus.NEEDS_CLARIFICATION

    # Complete input -> SUCCESS
    ok = await agent.run(
        PlannerInput(
            project_name="P",
            dataset_name="D",
            dataset_type="qa-pairs",
            description="Valid description",
            target_size=50,
            template_id="qa-pairs",
        ),
        ctx,
    )
    assert ok.status == AgentExecutionStatus.SUCCESS
    assert ok.prompt_version == "v1"
    assert ok.model_provider == "OLLAMA"

    # Provider unavailable -> FAILED
    fail_ctx = _build_context(tmp_path, fail_http=True)
    failed = await agent.run(
        PlannerInput(
            project_name="P",
            dataset_name="D",
            dataset_type="qa-pairs",
            description="Valid description",
            target_size=50,
        ),
        fail_ctx,
    )
    assert failed.status == AgentExecutionStatus.FAILED

    # Invalid input -> ValidationError caught by BaseAgent.run -> FAILED
    with pytest.raises(ValidationError):
        PlannerInput(project_name="", dataset_name="D", dataset_type="qa-pairs")


async def test_researcher_and_synthesizer_agents(tmp_path: Path) -> None:
    """Researcher and Synthesizer handle valid outputs, malformed JSON, and missing provider."""
    res_agent = ResearcherAgent()
    res_ctx = _build_context(
        tmp_path,
        {
            "sources": [
                {
                    "configured_identifier": "internal-notes",
                    "name": "Local Spec",
                    "identifier": "internal-notes",
                    "license_status": "MIT",
                    "suitability": "high",
                },
                {
                    "configured_identifier": "https://fabricated-source.example.com",
                    "name": "Fake External",
                    "identifier": "https://fabricated-source.example.com",
                    "license_status": "CC0",
                    "suitability": "high",
                },
            ],
            "unresolved_licensing_questions": [],
            "gaps": [],
        },
    )
    res_out = await res_agent.run(
        ResearcherInput(
            dataset_name="D",
            dataset_type="qa-pairs",
            description="Test",
            configured_sources=["internal-notes"],
        ),
        res_ctx,
    )
    assert res_out.status == AgentExecutionStatus.PASSED_WITH_WARNINGS
    assert res_out.output is not None
    assert res_out.output.retrieval_performed is False
    assert len(res_out.output.sources) == 1
    assert res_out.output.sources[0].configured_identifier == "internal-notes"
    assert res_out.output.sources[0].license_status == "unverified"
    assert res_out.output.sources[0].retrieval_status == "not_retrieved"
    assert res_out.output.rejected_unconfigured_sources == [
        "https://fabricated-source.example.com"
    ]
    assert any("retrieval and verification were not performed" in w for w in res_out.warnings)

    no_provider_res = await res_agent.run(
        ResearcherInput(dataset_name="D", dataset_type="qa-pairs", description="Test"),
        AgentExecutionContext(),
    )
    assert no_provider_res.status == AgentExecutionStatus.FAILED

    syn_agent = SynthesizerAgent()
    syn_ctx = _build_context(
        tmp_path,
        {
            "records": [
                {
                    "question": "What is SQLite?",
                    "answer": "An embedded SQL database.",
                    "category": "factual",
                    "origin": "real",
                },
                {
                    "question": "What is Python?",
                    "answer": "A programming language.",
                    "category": "factual",
                    "origin": "verified",
                },
                {
                    "question": "Excess record?",
                    "answer": "Should be rejected.",
                    "category": "factual",
                    "origin": "real",
                },
                "malformed-item",
            ]
        },
    )
    syn_out = await syn_agent.run(
        SynthesizerInput(
            dataset_name="D",
            dataset_type="qa-pairs",
            description="Test",
            schema_id="qa-pairs",
            batch_size=2,
        ),
        syn_ctx,
    )
    assert syn_out.status == AgentExecutionStatus.PASSED_WITH_WARNINGS
    assert syn_out.output is not None
    assert syn_out.output.generated_count == 4
    assert syn_out.output.accepted_count == 2
    assert syn_out.output.rejected_count == 2
    assert syn_out.output.excess_rejected_count == 1
    assert len(syn_out.output.records) == 2
    assert all(r["origin"] == "synthetic" for r in syn_out.output.records)

    bad_json_ctx = _build_context(tmp_path, raw_content="not-json")
    syn_bad = await syn_agent.run(
        SynthesizerInput(
            dataset_name="D",
            dataset_type="qa-pairs",
            description="Test",
            schema_id="qa-pairs",
        ),
        bad_json_ctx,
    )
    assert syn_bad.status == AgentExecutionStatus.FAILED


async def test_curator_validator_reviewer_benchmarker_exporter(tmp_path: Path) -> None:
    """Curator, Validator, Reviewer, Benchmarker, and Exporter enforce contracts."""
    ctx = _build_context(
        tmp_path,
        {
            "review_status": "passed",
            "findings": [],
            "licensing_concerns": [],
            "coverage_gaps": [],
        },
    )
    assert ctx.storage_service is not None
    ctx.storage_service.create_project_workspace("demo-proj")

    # Curator normalizes whitespace and flags duplicates without deleting
    curator = CuratorAgent()
    cur_res = await curator.run(
        CuratorInput(
            dataset_type="qa-pairs",
            records=[
                {
                    "record_id": "r1",
                    "question": "What   is   ADB?",
                    "answer": "Autonomous Dataset Builder",
                    "category": "general",
                    "origin": "synthetic",
                },
                {
                    "record_id": "r2",
                    "question": "What is ADB?",
                    "answer": "Autonomous Dataset Builder",
                    "category": "general",
                    "origin": "synthetic",
                },
            ],
        ),
        ctx,
    )
    assert cur_res.status == AgentExecutionStatus.PASSED_WITH_WARNINGS
    assert cur_res.output is not None
    assert cur_res.output.curated_count == 2
    assert cur_res.output.duplicate_record_ids == ["r2"]

    # Validator passes valid records and blocks invalid ones
    validator = ValidatorAgent()
    val_ok = await validator.run(
        ValidatorInput(
            schema_id="qa-pairs",
            schema_version="v1",
            records=cur_res.output.curated_records,
        ),
        ctx,
    )
    assert val_ok.status == AgentExecutionStatus.SUCCESS

    val_bad = await validator.run(
        ValidatorInput(
            schema_id="qa-pairs",
            schema_version="v1",
            records=[{"record_id": "bad", "question": "x"}],
        ),
        ctx,
    )
    assert val_bad.status == AgentExecutionStatus.BLOCKED

    # Reviewer
    reviewer = ReviewerAgent()
    rev_res = await reviewer.run(
        ReviewerInput(
            dataset_name="D",
            dataset_type="qa-pairs",
            records=cur_res.output.curated_records,
            validation_summary={"valid_count": 2, "invalid_count": 0},
        ),
        ctx,
    )
    assert rev_res.status == AgentExecutionStatus.SUCCESS
    assert rev_res.output is not None
    assert rev_res.output.human_review_performed is False

    # Benchmarker
    benchmarker = BenchmarkerAgent()
    bench_ok = await benchmarker.run(
        BenchmarkerInput(dataset_name="D", dataset_type="qa-pairs", record_count=2),
        ctx,
    )
    assert bench_ok.status == AgentExecutionStatus.SUCCESS

    bench_unsup = await benchmarker.run(
        BenchmarkerInput(
            dataset_name="D",
            dataset_type="qa-pairs",
            record_count=2,
            requested_methods=["mmlu"],
        ),
        ctx,
    )
    assert bench_unsup.status == AgentExecutionStatus.UNSUPPORTED

    # Exporter blocks when validation failed, succeeds when prerequisites pass
    exporter = ExporterAgent()
    exp_blocked = await exporter.run(
        ExporterInput(
            project_slug="demo-proj",
            dataset_name="D",
            schema_id="qa-pairs",
            record_count=2,
            validation_passed=False,
            review_status="passed",
        ),
        ctx,
    )
    assert exp_blocked.status == AgentExecutionStatus.BLOCKED

    exp_ok = await exporter.run(
        ExporterInput(
            project_slug="demo-proj",
            dataset_name="D",
            schema_id="qa-pairs",
            record_count=2,
            validation_passed=True,
            review_status="passed",
        ),
        ctx,
    )
    assert exp_ok.status == AgentExecutionStatus.SUCCESS
    assert exp_ok.output is not None
    assert exp_ok.output.commercial_ready is False
    manifest_bytes = ctx.storage_service.read_file(
        "demo-proj", "07_packaging/export_handoff_manifest.json"
    )
    assert b'"commercial_ready": false' in manifest_bytes
