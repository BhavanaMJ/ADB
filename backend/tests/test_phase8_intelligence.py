"""Phase 8 tests: Dataset Intelligence (text + tabular), targeted regeneration, budgets, RBAC."""

import json
import uuid
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.agents.base import AgentExecutionContext
from app.core.config import Settings, get_settings
from app.database.base import Base
from app.database.models.auth import ProjectRole, SystemRole
from app.database.models.dataset_artifact import ArtifactType, DatasetArtifact
from app.database.models.dataset_spec import DatasetSpecification
from app.database.models.project import Project
from app.database.models.workflow_run import WorkflowRun, WorkflowStatus
from app.database.session import create_db_engine, get_db
from app.intelligence import (
    DatasetIntelligenceService,
    IntelligenceExecutionError,
    TargetedRegenerationRequest,
    TargetedRegenerator,
)
from app.intelligence.service import _parse_records_bytes
from app.llm import LLMProvider, LLMProviderName, LLMResponse, ModelRouter, get_model_router
from app.main import create_app
from app.registries import PromptRegistry, SchemaRegistry
from app.storage import LocalStorage, StorageService, get_storage_service
from tests.auth_helpers import authenticate_client_as_admin


class _StubFreeProvider(LLMProvider):
    """Controlled offline stub provider for deterministic regeneration tests."""

    provider_name = LLMProviderName.OLLAMA

    def __init__(self, payloads: list[dict[str, Any]] | None = None, fail: bool = False) -> None:
        self._payloads = list(payloads or [])
        self._fail = fail
        self.calls = 0

    async def generate(self, request: Any) -> LLMResponse:
        raise NotImplementedError

    async def generate_structured(self, request: Any) -> LLMResponse:
        self.calls += 1
        if self._fail:
            raise RuntimeError("Simulated provider failure")
        payload = self._payloads.pop(0) if self._payloads else {"records": []}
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


def _build_intel_test_app(
    tmp_path: Path,
    *,
    router_override: ModelRouter | None = None,
) -> tuple[Any, sessionmaker[Session], StorageService, TestClient, Settings]:
    db_path = tmp_path / "intel.db"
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
    app = create_app()

    def _override_db() -> Generator[Session, None, None]:
        db = sf()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage_service] = lambda: storage
    if router_override is not None:
        app.dependency_overrides[get_model_router] = lambda: router_override

    return engine, sf, storage, TestClient(app), settings


def test_spec_diagnostics_and_modality_guard(tmp_path: Path) -> None:
    """Spec diagnostics detect missing/contradictory fields, never mutate spec, reject image."""
    _, sf, storage, client, settings = _build_intel_test_app(tmp_path / "spec")
    with client:
        authenticate_client_as_admin(client, sf)
        proj = client.post(
            "/api/v1/projects", json={"name": "SpecDiagProj", "category": "qa"}
        ).json()
        pid = uuid.UUID(proj["id"])

        with sf() as db:
            bad_spec = DatasetSpecification(
                project_id=pid,
                version=1,
                dataset_name="Broken Intent Spec",
                dataset_type="intent_classification",
                description="short",
                target_size=10,
                schema_definition={
                    "fields": [
                        {"name": "text", "field_type": "string", "min_length": 50, "max_length": 10}
                    ]
                },
                taxonomy={
                    "classes": ["billing", "refund"],
                    "target_distribution": {"billing": 0.8, "refund": 0.8, "unknown": 0.1},
                },
                acceptance_criteria={"min_records": 25},
            )
            img_spec = DatasetSpecification(
                project_id=pid,
                version=2,
                dataset_name="Vision Spec",
                dataset_type="image_classification",
                description="Out of scope vision dataset",
                target_size=10,
            )
            db.add_all([bad_spec, img_spec])
            db.commit()
            bad_id = str(bad_spec.id)
            img_id = str(img_spec.id)

        r = client.post(
            f"/api/v1/projects/{pid}/intelligence/spec-diagnostics",
            json={"specification_id": bad_id},
        )
        assert r.status_code == 200
        data = r.json()
        assert data["modality"] == "text"
        assert data["valid_for_generation"] is False
        finding_ids = {f["finding_id"] for f in data["findings"]}
        assert "spec_ambiguous_description" in finding_ids
        assert "spec_target_distribution_sum_mismatch" in finding_ids
        assert "spec_contradictory_length_text" in finding_ids
        assert "spec_contradictory_min_records" in finding_ids

        # Spec remains unmodified
        with sf() as db:
            persisted = db.get(DatasetSpecification, uuid.UUID(bad_id))
            assert persisted is not None
            assert persisted.description == "short"
            assert persisted.target_size == 10

        # Non-text/tabular modality rejected cleanly
        r_img = client.post(
            f"/api/v1/projects/{pid}/intelligence/spec-diagnostics",
            json={"specification_id": img_id},
        )
        assert r_img.status_code == 422


def test_text_intelligence_duplicates_balance_coverage_and_reproducibility(
    tmp_path: Path,
) -> None:
    """Text analysis detects duplicates, near-duplicates, imbalance, boilerplate, and gaps."""
    _, sf, storage, client, settings = _build_intel_test_app(tmp_path / "text")
    with client:
        authenticate_client_as_admin(client, sf)
        proj = client.post(
            "/api/v1/projects", json={"name": "TextIntelProj", "category": "intent"}
        ).json()
        pid = uuid.UUID(proj["id"])

        with sf() as db:
            spec = DatasetSpecification(
                project_id=pid,
                version=1,
                dataset_name="Support Intents",
                dataset_type="intent_classification",
                description="Customer support intent classification dataset with 3 classes.",
                target_size=10,
                schema_definition={
                    "fields": [
                        {"name": "text", "field_type": "string", "required": True},
                        {"name": "intent", "field_type": "string", "required": True},
                    ]
                },
                taxonomy={"classes": ["billing", "refund", "cancellation"]},
            )
            db.add(spec)
            db.commit()
            spec_id = str(spec.id)

        records = [
            {
                "record_id": "1",
                "text": "Please help me with my invoice charge",
                "intent": "billing",
            },
            {
                "record_id": "2",
                "text": "Please help me with my invoice charge",
                "intent": "billing",
            },
            {
                "record_id": "3",
                "text": "  please help me with my invoice charge  ",
                "intent": "billing",
            },
            {
                "record_id": "4",
                "text": "Please help me with my billing question",
                "intent": "billing",
            },
            {
                "record_id": "5",
                "text": "Please help me with my monthly statement",
                "intent": "billing",
            },
            {"record_id": "6", "text": "How do I request a refund [TODO]", "intent": "refund"},
        ]

        r1 = client.post(
            f"/api/v1/projects/{pid}/intelligence/analyze",
            json={
                "specification_id": spec_id,
                "records": records,
                "near_duplicate_enabled": True,
                "near_duplicate_threshold": 0.70,
            },
        )
        assert r1.status_code == 201
        rep1 = r1.json()
        assert rep1["report_version"] == 1
        assert rep1["modality"] == "text"
        ts = rep1["text_summary"]
        assert ts["exact_duplicate_count"] >= 1
        assert ts["normalized_duplicate_count"] >= 1
        assert ts["malformed_or_contradictory_count"] >= 1
        assert ts["repeated_template_count"] >= 3
        assert rep1["coverage_analysis"]["missing_categories"] == ["cancellation"]
        assert rep1["coverage_analysis"]["measured_coverage_ratio"] == round(2 / 3, 4)

        # Deterministic reproducibility on second run
        r2 = client.post(
            f"/api/v1/projects/{pid}/intelligence/analyze",
            json={
                "specification_id": spec_id,
                "records": records,
                "near_duplicate_enabled": True,
                "near_duplicate_threshold": 0.70,
            },
        )
        assert r2.status_code == 201
        rep2 = r2.json()
        assert rep2["report_version"] == 2
        assert rep2["deterministic_fingerprint"] == rep1["deterministic_fingerprint"]

        listed = client.get(f"/api/v1/projects/{pid}/intelligence/reports")
        assert listed.status_code == 200
        assert [r["report_version"] for r in listed.json()] == [2, 1]


def test_tabular_intelligence_checks_non_destructive_and_leakage(tmp_path: Path) -> None:
    """Tabular analysis detects schema, nulls, types, ranges, duplicates, outliers, leakage."""
    _, sf, storage, client, _ = _build_intel_test_app(tmp_path / "tab")
    with client:
        authenticate_client_as_admin(client, sf)
        proj = client.post(
            "/api/v1/projects", json={"name": "TabIntelProj", "category": "tabular"}
        ).json()
        pid = uuid.UUID(proj["id"])

        with sf() as db:
            spec = DatasetSpecification(
                project_id=pid,
                version=1,
                dataset_name="Customer Metrics Table",
                dataset_type="tabular",
                description="Structured customer metrics tabular dataset.",
                target_size=10,
                schema_definition={
                    "modality": "tabular",
                    "fields": [
                        {"name": "id", "field_type": "integer", "unique": True},
                        {"name": "age", "field_type": "integer", "min_value": 18, "max_value": 100},
                        {"name": "min_spend", "field_type": "number"},
                        {"name": "max_spend", "field_type": "number"},
                        {"name": "const_col", "field_type": "string"},
                    ],
                },
            )
            db.add(spec)
            db.commit()
            spec_id = str(spec.id)

        rows = [
            {
                "id": 1,
                "age": 25,
                "min_spend": 10.0,
                "max_spend": 50.0,
                "const_col": "A",
                "split": "train",
            },
            {
                "id": 1,
                "age": 25,
                "min_spend": 10.0,
                "max_spend": 50.0,
                "const_col": "A",
                "split": "test",
            },
            {
                "id": 2,
                "age": 30,
                "min_spend": 20.0,
                "max_spend": 60.0,
                "const_col": "A",
                "split": "train",
            },
            {
                "id": 3,
                "age": 35,
                "min_spend": 30.0,
                "max_spend": 70.0,
                "const_col": "A",
                "split": "train",
            },
            {
                "id": 4,
                "age": 40,
                "min_spend": 40.0,
                "max_spend": 80.0,
                "const_col": "A",
                "split": "train",
            },
            {
                "id": 5,
                "age": 150,
                "min_spend": 90.0,
                "max_spend": 20.0,
                "const_col": "A",
                "split": "train",
            },
            {
                "id": 6,
                "age": None,
                "min_spend": 50.0,
                "max_spend": 90.0,
                "const_col": "A",
                "split": "train",
            },
        ]

        r = client.post(
            f"/api/v1/projects/{pid}/intelligence/analyze",
            json={"specification_id": spec_id, "records": rows},
        )
        assert r.status_code == 201
        rep = r.json()
        assert rep["modality"] == "tabular"
        tab = rep["tabular_summary"]
        assert tab["row_count"] == 7
        assert tab["null_counts_by_column"]["age"] == 1
        assert tab["duplicate_key_count"] >= 1
        assert "const_col" in tab["constant_columns"]
        assert tab["cross_column_violation_count"] == 1
        assert tab["leakage_indicator_count"] >= 1
        age_stats = next(s for s in tab["numeric_stats"] if s["column"] == "age")
        assert age_stats["range_violation_count"] == 1
        assert age_stats["iqr_outlier_count"] >= 1


def test_targeted_regeneration_preserves_records_bounds_retries_and_respects_budget(
    tmp_path: Path,
) -> None:
    """Targeted regeneration preserves records, validates new ones, bounds retries & budget."""
    repo_root = Path(__file__).resolve().parents[2]
    settings = Settings(
        adb_workspace_root=tmp_path / "regen",
        projects_dir="projects",
        prompts_dir=str(repo_root / "prompts"),
        schemas_dir=str(repo_root / "schemas"),
        dataset_templates_dir=str(repo_root / "dataset_templates"),
        default_local_model="test-local-model",
        paid_api_enabled=False,
        monthly_api_budget=0.0,
    )
    stub = _StubFreeProvider(
        payloads=[
            {
                "records": [
                    {
                        "record_id": "new-1",
                        "question": "How do I cancel my subscription plan?",
                        "answer": "Go to billing settings and click Cancel Plan.",
                        "category": "cancellation",
                        "origin": "synthetic",
                    },
                    {
                        "record_id": "bad-short",
                        "question": "",
                        "answer": "",
                        "category": "cancellation",
                    },
                ]
            }
        ]
    )
    router = ModelRouter(settings=settings, providers={LLMProviderName.OLLAMA: stub})
    _, sf, storage, client, _ = _build_intel_test_app(tmp_path / "regen", router_override=router)

    with client:
        authenticate_client_as_admin(client, sf)
        proj = client.post("/api/v1/projects", json={"name": "RegenProj", "category": "qa"}).json()
        pid = uuid.UUID(proj["id"])
        slug = proj["slug"]

        with sf() as db:
            spec = DatasetSpecification(
                project_id=pid,
                version=1,
                dataset_name="QA Support",
                dataset_type="qa",
                description="QA support dataset with schema qa_pair.",
                target_size=4,
                schema_definition={"schema_id": "qa-pairs", "schema_version": "v1"},
                taxonomy={"classes": ["billing", "cancellation"]},
            )
            db.add(spec)
            db.commit()

            wf = WorkflowRun(
                project_id=pid,
                specification_id=spec.id,
                status=WorkflowStatus.COMPLETED,
                current_stage="export",
            )
            db.add(wf)
            db.commit()

            existing = [
                {
                    "record_id": "orig-1",
                    "question": "Where can I download my invoice?",
                    "answer": "Open the Invoices tab in your account.",
                    "category": "billing",
                    "origin": "synthetic",
                }
            ]
            rel_path = f"workflows/{wf.id}/02_generation/initial.jsonl"
            meta = storage.save_file(
                slug,
                rel_path,
                (json.dumps(existing[0]) + "\n").encode("utf-8"),
                overwrite=True,
            )
            art = DatasetArtifact(
                project_id=pid,
                workflow_run_id=wf.id,
                artifact_type=ArtifactType.GENERATION,
                artifact_format="jsonl",
                relative_path=rel_path,
                filename="initial.jsonl",
                mime_type="application/x-ndjson",
                file_size=meta.size_bytes,
                sha256_checksum=meta.sha256,
                record_count=1,
                version=1,
            )
            db.add(art)
            db.commit()
            spec_id = str(spec.id)
            wf_id = str(wf.id)
            art_id = str(art.id)

        r_regen = client.post(
            f"/api/v1/projects/{pid}/intelligence/regenerate",
            json={
                "specification_id": spec_id,
                "workflow_run_id": wf_id,
                "dataset_artifact_id": art_id,
                "target_categories": ["cancellation"],
                "reason": "Missing cancellation category",
                "records_per_category": 2,
                "max_attempts": 2,
            },
        )
        assert r_regen.status_code == 200
        out = r_regen.json()
        assert out["existing_accepted_preserved"] == 1
        assert out["newly_accepted_count"] == 1
        assert out["total_rejected_count"] >= 1
        assert out["resulting_record_count"] == 2
        assert out["output_artifact_version"] == 2
        assert out["attempts_executed"] == 2

        # Failing provider respects max_attempts bound and reports failure cleanly
        failing_router = ModelRouter(
            settings=settings, providers={LLMProviderName.OLLAMA: _StubFreeProvider(fail=True)}
        )
        with sf() as db:
            svc = DatasetIntelligenceService(
                db=db, storage=storage, settings=settings, model_router=failing_router
            )
            import asyncio

            failed_out = asyncio.run(
                svc.regenerate_deficient_records(
                    project_id=pid,
                    req=TargetedRegenerationRequest(
                        specification_id=spec_id,
                        workflow_run_id=wf_id,
                        dataset_artifact_id=art_id,
                        target_categories=["cancellation"],
                        reason="Test bounded failure",
                        max_attempts=2,
                    ),
                )
            )
            assert failed_out.status == "failed"
            assert failed_out.attempts_executed == 2
            assert failed_out.newly_accepted_count == 0
            assert failed_out.existing_accepted_preserved == 1

        # Paid-only ModelRouter restriction blocks paid calls when paid_api_enabled=False
        paid_only_router = ModelRouter(settings=settings, providers={})
        with sf() as db:
            svc_paid = DatasetIntelligenceService(
                db=db, storage=storage, settings=settings, model_router=paid_only_router
            )
            import asyncio

            budget_out = asyncio.run(
                svc_paid.regenerate_deficient_records(
                    project_id=pid,
                    req=TargetedRegenerationRequest(
                        specification_id=spec_id,
                        workflow_run_id=wf_id,
                        dataset_artifact_id=art_id,
                        target_categories=["cancellation"],
                        reason="Test paid budget block",
                        max_attempts=1,
                    ),
                )
            )
            assert budget_out.status == "failed"
            assert budget_out.attempts_executed == 1


def test_intelligence_rbac_and_cross_project_isolation(tmp_path: Path) -> None:
    """Reviewers can read reports/diagnostics but not mutate; non-members get 403."""
    _, sf, _, client, _ = _build_intel_test_app(tmp_path / "rbac")
    with client:
        authenticate_client_as_admin(client, sf)

        proj_a = client.post(
            "/api/v1/projects", json={"name": "IntelProjA", "category": "qa"}
        ).json()
        pid_a = uuid.UUID(proj_a["id"])
        with sf() as db:
            spec = DatasetSpecification(
                project_id=pid_a,
                version=1,
                dataset_name="SpecA",
                dataset_type="qa",
                description="Spec A description for RBAC test.",
                target_size=5,
                schema_definition={"schema_id": "qa-pairs", "schema_version": "v1"},
            )
            db.add(spec)
            db.commit()
            spec_id = str(spec.id)

        # Reviewer on ProjA, outsider has no membership
        r_rev = client.post(
            "/api/v1/auth/users",
            json={
                "username": "reviewer1",
                "email": "rev1@example.com",
                "password": "Password123!",
                "system_role": SystemRole.USER.value,
            },
        )
        assert r_rev.status_code == 201
        rev_id = r_rev.json()["id"]

        r_out_user = client.post(
            "/api/v1/auth/users",
            json={
                "username": "outsider1",
                "email": "out1@example.com",
                "password": "Password123!",
                "system_role": SystemRole.USER.value,
            },
        )
        assert r_out_user.status_code == 201

        assert (
            client.post(
                f"/api/v1/projects/{pid_a}/memberships",
                json={"user_id": rev_id, "role": ProjectRole.REVIEWER.value},
            ).status_code
            == 201
        )

        # Login as reviewer1
        r_login = client.post(
            "/api/v1/auth/login",
            json={"identifier": "reviewer1", "password": "Password123!"},
        )
        client.headers["X-CSRF-Token"] = r_login.json()["csrf_token"]
        assert client.get(f"/api/v1/projects/{pid_a}/intelligence/reports").status_code == 200
        assert (
            client.post(
                f"/api/v1/projects/{pid_a}/intelligence/spec-diagnostics",
                json={"specification_id": spec_id},
            ).status_code
            == 200
        )
        # Reviewer blocked from mutating endpoints
        assert (
            client.post(
                f"/api/v1/projects/{pid_a}/intelligence/analyze",
                json={"specification_id": spec_id, "records": [{"question": "q", "answer": "a"}]},
            ).status_code
            == 403
        )
        assert (
            client.post(
                f"/api/v1/projects/{pid_a}/intelligence/regenerate",
                json={
                    "specification_id": spec_id,
                    "target_categories": ["billing"],
                    "reason": "Reviewer should be blocked",
                },
            ).status_code
            == 403
        )

        # Login as outsider -> 403 on all ProjA intelligence endpoints
        r_out = client.post(
            "/api/v1/auth/login",
            json={"identifier": "outsider1", "password": "Password123!"},
        )
        client.headers["X-CSRF-Token"] = r_out.json()["csrf_token"]
        assert client.get(f"/api/v1/projects/{pid_a}/intelligence/reports").status_code == 403
        assert (
            client.post(
                f"/api/v1/projects/{pid_a}/intelligence/spec-diagnostics",
                json={"specification_id": spec_id},
            ).status_code
            == 403
        )


def test_regeneration_enforces_category_matching_and_fail_closed_schema(tmp_path: Path) -> None:
    """Regeneration rejects mismatched/missing categories and fails closed without valid schema."""
    import asyncio

    repo_root = Path(__file__).resolve().parents[2]
    settings = Settings(
        adb_workspace_root=tmp_path / "cat",
        projects_dir="projects",
        prompts_dir=str(repo_root / "prompts"),
        schemas_dir=str(repo_root / "schemas"),
        dataset_templates_dir=str(repo_root / "dataset_templates"),
        default_local_model="test-local-model",
        paid_api_enabled=False,
    )
    stub = _StubFreeProvider(
        payloads=[
            {
                "records": [
                    {
                        "record_id": "ok-1",
                        "question": "How do I cancel my plan today?",
                        "answer": "Go to settings and cancel.",
                        "category": "cancellation",
                        "origin": "synthetic",
                    },
                    {
                        "record_id": "wrong-cat",
                        "question": "Where is my monthly invoice?",
                        "answer": "Check billing.",
                        "category": "billing",
                        "origin": "synthetic",
                    },
                    {
                        "record_id": "missing-cat",
                        "question": "Can I pause my account?",
                        "answer": "Contact support.",
                        "category": "",
                        "origin": "synthetic",
                    },
                ]
            }
        ]
    )
    router = ModelRouter(settings=settings, providers={LLMProviderName.OLLAMA: stub})
    _, sf, storage, _, _ = _build_intel_test_app(tmp_path / "cat", router_override=router)
    ctx = AgentExecutionContext(
        model_router=router,
        prompt_registry=PromptRegistry(settings.resolved_prompts_dir),
        schema_registry=SchemaRegistry(settings.resolved_schemas_dir),
        storage_service=storage,
    )

    with sf() as db:
        proj = Project(
            name="CatProj",
            slug="catproj",
            category="qa",
            storage_path=str(tmp_path / "catproj"),
        )
        db.add(proj)
        db.commit()

        spec_reg = DatasetSpecification(
            project_id=proj.id,
            version=1,
            dataset_name="RegSpec",
            dataset_type="qa",
            description="Registered schema QA spec",
            target_size=4,
            schema_definition={"schema_id": "qa-pairs", "schema_version": "v1"},
            taxonomy={"classes": ["billing", "cancellation"]},
        )
        spec_inline = DatasetSpecification(
            project_id=proj.id,
            version=2,
            dataset_name="InlineSpec",
            dataset_type="qa",
            description="Inline schema QA spec",
            target_size=4,
            schema_definition={
                "fields": [
                    {"name": "record_id", "field_type": "string", "required": True},
                    {"name": "question", "field_type": "string", "required": True},
                    {"name": "answer", "field_type": "string", "required": True},
                    {"name": "category", "field_type": "string", "required": True},
                    {"name": "origin", "field_type": "string", "required": True},
                ]
            },
            taxonomy={"classes": ["billing", "cancellation"]},
        )
        spec_no_schema = DatasetSpecification(
            project_id=proj.id,
            version=3,
            dataset_name="NoSchemaSpec",
            dataset_type="qa",
            description="Missing schema spec",
            target_size=4,
            schema_definition={},
        )
        spec_bad_ref = DatasetSpecification(
            project_id=proj.id,
            version=4,
            dataset_name="BadRefSpec",
            dataset_type="qa",
            description="Invalid schema_id spec",
            target_size=4,
            schema_definition={"schema_id": "nonexistent-schema", "schema_version": "v1"},
        )
        spec_no_cat_field = DatasetSpecification(
            project_id=proj.id,
            version=5,
            dataset_name="NoCatFieldSpec",
            dataset_type="qa",
            description="Inline schema without category field",
            target_size=4,
            schema_definition={"fields": [{"name": "question", "field_type": "string"}]},
        )
        db.add_all([spec_reg, spec_inline, spec_no_schema, spec_bad_ref, spec_no_cat_field])
        db.commit()

        regen = TargetedRegenerator()
        final_recs, out = asyncio.run(
            regen.regenerate(
                spec=spec_reg,
                existing_records=[],
                request=TargetedRegenerationRequest(
                    specification_id=str(spec_reg.id),
                    target_categories=["cancellation"],
                    reason="Fill cancellation",
                    records_per_category=3,
                    max_attempts=1,
                ),
                context=ctx,
            )
        )
        assert out.newly_accepted_count == 1
        assert out.total_rejected_count == 2
        assert len(final_recs) == 1
        assert final_recs[0]["category"] == "cancellation"

        stub._payloads = [
            {
                "records": [
                    {
                        "record_id": "in-1",
                        "question": "How to cancel?",
                        "answer": "Settings.",
                        "category": "cancellation",
                        "origin": "synthetic",
                    }
                ]
            }
        ]
        _, out_inline = asyncio.run(
            regen.regenerate(
                spec=spec_inline,
                existing_records=[],
                request=TargetedRegenerationRequest(
                    specification_id=str(spec_inline.id),
                    target_categories=["cancellation"],
                    reason="Inline test",
                    records_per_category=1,
                    max_attempts=1,
                ),
                context=ctx,
            )
        )
        assert out_inline.newly_accepted_count == 1

        for bad_spec in (spec_no_schema, spec_bad_ref, spec_no_cat_field):
            recs_bad, out_bad = asyncio.run(
                regen.regenerate(
                    spec=bad_spec,
                    existing_records=[{"question": "orig", "answer": "orig"}],
                    request=TargetedRegenerationRequest(
                        specification_id=str(bad_spec.id),
                        target_categories=["cancellation"],
                        reason="Should fail closed",
                        max_attempts=1,
                    ),
                    context=ctx,
                )
            )
            assert out_bad.status == "failed"
            assert out_bad.newly_accepted_count == 0
            assert out_bad.output_artifact_id is None
            assert len(recs_bad) == 1


def test_semantic_similarity_reporting_and_malformed_record_parsing(tmp_path: Path) -> None:
    """Semantic similarity reports accurately; non-object inputs fail closed."""
    _, sf, storage, client, settings = _build_intel_test_app(tmp_path / "sem")
    with client:
        authenticate_client_as_admin(client, sf)
        proj = client.post("/api/v1/projects", json={"name": "SemProj", "category": "qa"}).json()
        pid = uuid.UUID(proj["id"])
        with sf() as db:
            spec = DatasetSpecification(
                project_id=pid,
                version=1,
                dataset_name="SemSpec",
                dataset_type="qa",
                description="Semantic similarity reporting test spec.",
                target_size=5,
                schema_definition={"schema_id": "qa-pairs", "schema_version": "v1"},
            )
            db.add(spec)
            db.commit()
            spec_id = str(spec.id)

        for enabled_flag in (False, True):
            r = client.post(
                f"/api/v1/projects/{pid}/intelligence/analyze",
                json={
                    "specification_id": spec_id,
                    "records": [{"question": "How are you?", "answer": "Fine."}],
                    "semantic_similarity_enabled": enabled_flag,
                },
            )
            assert r.status_code == 201
            rep = r.json()
            assert rep["text_summary"]["semantic_similarity_checked"] is False
            assert rep["text_summary"]["semantic_near_duplicate_count"] is None
            assert any("semantic similarity" in c.lower() for c in rep["checks_not_performed"])

    with pytest.raises(IntelligenceExecutionError, match="JSON object"):
        _parse_records_bytes(b'{"a": 1}\n123\n', "bad.jsonl")
    with pytest.raises(IntelligenceExecutionError, match="JSON object"):
        _parse_records_bytes(b'[{"a": 1}, "not-an-object"]', "bad.json")
    assert _parse_records_bytes(b"a,b\n1,2\n", "ok.csv") == [{"a": "1", "b": "2"}]
    assert _parse_records_bytes(b'{"a": 1}\n{"a": 2}\n', "ok.jsonl") == [{"a": 1}, {"a": 2}]
