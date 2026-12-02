"""Tests for Parquet lossless round-trip, immutable exports, ZIP hardening, isolation & E2E."""

import asyncio
import hashlib
import json
import stat
import uuid
import zipfile
from pathlib import Path
from unittest.mock import patch

import httpx
import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.agents.base import AgentExecutionContext
from app.agents.exporter.agent import ExporterAgent, ExporterInput
from app.api.artifacts import get_artifact_service
from app.api.workflows import get_workflow_service
from app.benchmarking import BenchmarkEngine
from app.core.config import Settings, get_settings
from app.database.base import Base
from app.database.models import ArtifactType, DatasetArtifact
from app.database.session import create_db_engine, get_db
from app.exporting import (
    ExportConflictError,
    ExportEngineError,
    ExportService,
    JsonlExporter,
    ParquetExporter,
    ParquetUnavailableError,
    ReviewAcceptanceRequest,
    ReviewPackageError,
    ReviewPackageGenerator,
    safe_extract_zip,
)
from app.llm import ModelRouter, OllamaProvider
from app.main import create_app
from app.registries import DatasetSchemaDefinition, SchemaFieldSpec, SchemaRegistry
from app.services.artifact_service import ArtifactService
from app.services.workflow_service import WorkflowService
from app.storage import LocalStorage, StorageService, get_storage_service
from app.storage.exceptions import InvalidSlugError, PathTraversalError
from app.validators import DuplicateDetector, ValidationPipeline
from tests.auth_helpers import authenticate_client_as_admin
from worker import WorkflowWorker, get_workflow_worker


def _sample_records() -> list[dict[str, object]]:
    return [
        {
            "record_id": "rec-1",
            "question": "What is Apache Parquet?",
            "answer": "A columnar storage file format.",
            "category": "storage",
            "origin": "synthetic",
        },
        {
            "record_id": "rec-2",
            "question": "What is JSONL?",
            "answer": "Newline-delimited JSON objects.",
            "category": "formats",
            "origin": "sourced",
            "source_id": "local-spec",
        },
    ]


def _seed_mandatory_reports(
    *,
    storage: StorageService,
    project_slug: str,
    workflow_id: str,
    schema_reg: SchemaRegistry,
    records: list[dict[str, object]],
) -> None:
    """Persist real validation, deduplication, and benchmark reports for review packaging."""
    dedup = DuplicateDetector().run(
        records,  # type: ignore[arg-type]
        workflow_id=workflow_id,
        project_id="p1",
        dataset_name="DS",
    )
    DuplicateDetector.persist_report(storage, project_slug, dedup)
    val = ValidationPipeline().validate(
        schema_registry=schema_reg,
        schema_id="qa-pairs",
        records=records,
        workflow_id=workflow_id,
        project_id="p1",
        dataset_name="DS",
    )
    ValidationPipeline.persist_report(storage, project_slug, val)
    bench, _ = BenchmarkEngine().run(
        records=records,  # type: ignore[arg-type]
        dataset_name="DS",
        dataset_type="qa-pairs",
        schema_id="qa-pairs",
        schema=schema_reg.load_schema("qa-pairs"),
        valid_record_count=val.valid_records,
        workflow_id=workflow_id,
        project_id="p1",
    )
    BenchmarkEngine.persist_report(storage, project_slug, bench)


def test_parquet_lossless_roundtrip_all_types_and_edge_cases(tmp_path: Path) -> None:
    """Verify Parquet round-trip value reconstruction for all schema types and edge cases."""
    projects_dir = tmp_path / "projects"
    storage = StorageService(LocalStorage(projects_dir))
    storage.create_project_workspace("pq-proj")

    schema = DatasetSchemaDefinition(
        schema_id="rich",
        version="v1",
        title="Rich Schema",
        description="Tests all Parquet types, nested structures, nullability, and extra fields",
        fields=[
            SchemaFieldSpec(name="record_id", field_type="string", required=True),
            SchemaFieldSpec(name="count", field_type="integer", required=False, nullable=True),
            SchemaFieldSpec(name="score", field_type="number", required=False, nullable=True),
            SchemaFieldSpec(name="active", field_type="boolean", required=False, nullable=True),
            SchemaFieldSpec(name="tags", field_type="array", required=True),
            SchemaFieldSpec(name="meta", field_type="object", required=True),
        ],
    )

    records: list[dict[str, object]] = [
        {
            "record_id": "unicode-αβγ-1",
            "count": 42,
            "score": 3.14159,
            "active": True,
            "tags": ["alpha", "beta"],
            "meta": {"nested": {"k": [1, 2]}, "empty": {}},
            "extra_info": {"note": "preserved"},
        },
        {
            "record_id": "nulls-2",
            "count": None,
            "score": None,
            "active": False,
            "tags": [],
            "meta": {},
            "extra_info": None,
        },
    ]

    info = ParquetExporter().export_records(
        storage=storage,
        project_slug="pq-proj",
        records=records,  # type: ignore[arg-type]
        schema=schema,
        relative_path="07_packaging/parquet/rich.parquet",
    )
    assert info.verified is True
    assert info.record_count == 2

    # Empty dataset with registered schema also succeeds
    empty_info = ParquetExporter().export_records(
        storage=storage,
        project_slug="pq-proj",
        records=[],
        schema=schema,
        relative_path="07_packaging/parquet/empty.parquet",
    )
    assert empty_info.verified is True
    assert empty_info.record_count == 0

    # Missing PyArrow raises ParquetUnavailableError without silent fallback
    with (
        patch("app.exporting.parquet_exporter.importlib.import_module", side_effect=ImportError),
        pytest.raises(ParquetUnavailableError),
    ):
        ParquetExporter().export_records(
            storage=storage,
            project_slug="pq-proj",
            records=records,  # type: ignore[arg-type]
            schema=schema,
        )


def test_immutable_exports_safe_rollback_and_versioning(tmp_path: Path) -> None:
    """Verify v1 stays intact on failed v2 rollback, idempotent retries, and conflict errors."""
    projects_dir = tmp_path / "projects"
    storage = StorageService(LocalStorage(projects_dir))
    storage.create_project_workspace("imm-proj")
    reg = SchemaRegistry(Settings().resolved_schemas_dir)
    schema = reg.load_schema("qa-pairs")
    records_v1 = _sample_records()
    wf_id = "wf-immutable"
    _seed_mandatory_reports(
        storage=storage,
        project_slug="imm-proj",
        workflow_id=wf_id,
        schema_reg=reg,
        records=records_v1,
    )

    # Path traversal & invalid slug blocked
    with pytest.raises(InvalidSlugError):
        ExportService().export_dataset(
            storage=storage,
            project_id="p1",
            project_slug="../escape",
            workflow_id=wf_id,
            dataset_name="DS",
            dataset_type="qa-pairs",
            schema=schema,
            records=records_v1,  # type: ignore[arg-type]
        )
    with pytest.raises(PathTraversalError):
        JsonlExporter().export_records(
            storage=storage,
            project_slug="imm-proj",
            records=records_v1,  # type: ignore[arg-type]
            relative_path="../escape.jsonl",
        )

    # 1. Create valid export v1
    res_v1 = ExportService().export_dataset(
        storage=storage,
        project_id="p1",
        project_slug="imm-proj",
        workflow_id=wf_id,
        dataset_name="ImmDS",
        dataset_type="qa-pairs",
        schema=schema,
        records=records_v1,  # type: ignore[arg-type]
    )
    assert res_v1.export_version == 1
    v1_jsonl = storage.read_file(
        "imm-proj", f"workflows/{wf_id}/07_packaging/v1/jsonl/dataset.jsonl"
    )

    # 2. Idempotent retry with identical records returns v1 without error or overwrite
    res_v1_retry = ExportService().export_dataset(
        storage=storage,
        project_id="p1",
        project_slug="imm-proj",
        workflow_id=wf_id,
        dataset_name="ImmDS",
        dataset_type="qa-pairs",
        schema=schema,
        records=records_v1,  # type: ignore[arg-type]
    )
    assert res_v1_retry.export_version == 1
    assert (
        storage.read_file("imm-proj", f"workflows/{wf_id}/07_packaging/v1/jsonl/dataset.jsonl")
        == v1_jsonl
    )

    # 3. Pinning v1 with different records raises ExportConflictError without altering v1
    records_v2 = [records_v1[0]]
    with pytest.raises(ExportConflictError):
        ExportService().export_dataset(
            storage=storage,
            project_id="p1",
            project_slug="imm-proj",
            workflow_id=wf_id,
            dataset_name="ImmDS",
            dataset_type="qa-pairs",
            export_version=1,
            schema=schema,
            records=records_v2,  # type: ignore[arg-type]
        )
    assert (
        storage.read_file("imm-proj", f"workflows/{wf_id}/07_packaging/v1/jsonl/dataset.jsonl")
        == v1_jsonl
    )

    # 4. Auto-versioned v2 fails halfway -> v1 stays intact, partial v2 files cleaned up
    with (
        patch.object(ParquetExporter, "export_with_splits", side_effect=RuntimeError("disk full")),
        pytest.raises(RuntimeError, match="disk full"),
    ):
        ExportService().export_dataset(
            storage=storage,
            project_id="p1",
            project_slug="imm-proj",
            workflow_id=wf_id,
            dataset_name="ImmDS",
            dataset_type="qa-pairs",
            schema=schema,
            records=records_v2,  # type: ignore[arg-type]
        )
    assert (
        storage.read_file("imm-proj", f"workflows/{wf_id}/07_packaging/v1/jsonl/dataset.jsonl")
        == v1_jsonl
    )
    assert not (
        projects_dir / "imm-proj" / f"workflows/{wf_id}/07_packaging/v2/README.md"
    ).exists()
    assert not (
        projects_dir / "imm-proj" / f"workflows/{wf_id}/07_packaging/v2/jsonl/dataset.jsonl"
    ).exists()

    # 5. Retry v2 succeeds cleanly
    res_v2 = ExportService().export_dataset(
        storage=storage,
        project_id="p1",
        project_slug="imm-proj",
        workflow_id=wf_id,
        dataset_name="ImmDS",
        dataset_type="qa-pairs",
        schema=schema,
        records=records_v2,  # type: ignore[arg-type]
        include_review_package=False,
    )
    assert res_v2.export_version == 2
    assert (
        storage.read_file("imm-proj", f"workflows/{wf_id}/07_packaging/v1/jsonl/dataset.jsonl")
        == v1_jsonl
    )


def test_review_package_completeness_and_zip_hardening(tmp_path: Path) -> None:
    """Verify ZIP includes schema & mandatory reports, fails closed, and hardens extraction."""
    projects_dir = tmp_path / "projects"
    storage = StorageService(LocalStorage(projects_dir))
    storage.create_project_workspace("rev-proj")
    reg = SchemaRegistry(Settings().resolved_schemas_dir)
    schema = reg.load_schema("qa-pairs")
    records = _sample_records()

    # Missing mandatory reports must fail closed
    gen = ReviewPackageGenerator()
    with pytest.raises(ReviewPackageError, match="Missing mandatory report"):
        gen.generate(
            storage=storage,
            project_slug="rev-proj",
            workflow_id="wf-missing",
            dataset_name="RevDS",
            schema=schema,
            records=records,  # type: ignore[arg-type]
            dataset_card_markdown="# RevDS\n",
            export_manifest_payload={"commercial_ready": False},
            workflow_metadata={"workflow_id": "wf-missing"},
        )

    # Seed mandatory reports and generate complete ZIP
    _seed_mandatory_reports(
        storage=storage,
        project_slug="rev-proj",
        workflow_id="wf-ok",
        schema_reg=reg,
        records=records,
    )
    manifest = gen.generate(
        storage=storage,
        project_slug="rev-proj",
        workflow_id="wf-ok",
        dataset_name="RevDS",
        schema=schema,
        records=records,  # type: ignore[arg-type]
        dataset_card_markdown="# RevDS\n",
        export_manifest_payload={"commercial_ready": False},
        workflow_metadata={"workflow_id": "wf-ok", "openrouter_api_key": "secret-val"},
    )
    zip_path = projects_dir / "rev-proj" / manifest.package_path
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        assert "CHATGPT_REVIEW_RESULT.schema.json" in names
        assert "validation_report.json" in names
        assert "deduplication_report.json" in names
        assert "benchmark_report.json" in names
        assert "package_manifest.json" in names
        pkg_man = json.loads(zf.read("package_manifest.json"))
        man_paths = {f["path"] for f in pkg_man["files"]}
        assert "CHATGPT_REVIEW_RESULT.schema.json" in man_paths
        wf_meta = json.loads(zf.read("workflow_metadata.json"))
        assert "openrouter_api_key" not in wf_meta

    # ZIP extraction hardening tests
    extract_dest = tmp_path / "extract_dest"
    # 1. Traversal
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../../evil.txt", b"pwned")
    with pytest.raises(ReviewPackageError, match="traversal|Unsafe"):
        safe_extract_zip(evil_zip, extract_dest)

    # 2. Absolute path
    abs_zip = tmp_path / "abs.zip"
    with zipfile.ZipFile(abs_zip, "w") as zf:
        zf.writestr("/etc/passwd", b"x")
    with pytest.raises(ReviewPackageError, match="Unsafe ZIP member"):
        safe_extract_zip(abs_zip, extract_dest)

    # 3. Forbidden file (.env / .db)
    sec_zip = tmp_path / "sec.zip"
    with zipfile.ZipFile(sec_zip, "w") as zf:
        zf.writestr(".env", b"KEY=1")
    with pytest.raises(ReviewPackageError, match="Forbidden"):
        safe_extract_zip(sec_zip, extract_dest)

    # 4. Duplicate member paths
    dup_zip = tmp_path / "dup.zip"
    with zipfile.ZipFile(dup_zip, "w") as zf:
        zf.writestr("a.txt", b"one")
        zf.writestr("a.txt", b"two")
    with pytest.raises(ReviewPackageError, match="Duplicate ZIP member"):
        safe_extract_zip(dup_zip, extract_dest)

    # 5. Symlink entry
    sym_zip = tmp_path / "sym.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        zi = zipfile.ZipInfo("link.txt")
        zi.create_system = 3  # Unix
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, b"/etc/passwd")
    with pytest.raises(ReviewPackageError, match="Symlink"):
        safe_extract_zip(sym_zip, extract_dest)

    # 6. Size limit (ZIP bomb guard)
    big_zip = tmp_path / "big.zip"
    with zipfile.ZipFile(big_zip, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("big.txt", b"A" * 2048)
    with pytest.raises(ReviewPackageError, match="exceeds limit"):
        safe_extract_zip(big_zip, extract_dest, max_member_bytes=512)


def test_review_import_unverified_and_explicit_acceptance(tmp_path: Path) -> None:
    """Fabricated approved JSON stays unverified until explicit operator acceptance."""
    projects_dir = tmp_path / "projects"
    storage = StorageService(LocalStorage(projects_dir))
    storage.create_project_workspace("acc-proj")
    reg = SchemaRegistry(Settings().resolved_schemas_dir)
    schema = reg.load_schema("qa-pairs")
    records = _sample_records()
    wf_id = "wf-acc"
    _seed_mandatory_reports(
        storage=storage,
        project_slug="acc-proj",
        workflow_id=wf_id,
        schema_reg=reg,
        records=records,
    )
    gen = ReviewPackageGenerator()
    manifest = gen.generate(
        storage=storage,
        project_slug="acc-proj",
        workflow_id=wf_id,
        dataset_name="AccDS",
        schema=schema,
        records=records,  # type: ignore[arg-type]
        dataset_card_markdown="# AccDS\n",
        export_manifest_payload={"commercial_ready": False},
        workflow_metadata={"workflow_id": wf_id},
    )

    payload = {
        "workflow_id": wf_id,
        "dataset_name": "AccDS",
        "review_status": "approved",
        "findings": [],
        "severity": "info",
        "affected_record_ids": [],
        "recommended_actions": [],
        "reviewer_type": "chatgpt_independent",
        "reviewed_at": "2026-12-02T12:00:00Z",
        "review_package_checksum": manifest.package_sha256,
        "review_performed": True,
    }

    # Wrong checksum & wrong workflow rejected
    bad_chk = dict(payload, review_package_checksum="0" * 64)
    with pytest.raises(ReviewPackageError, match="checksum mismatch"):
        gen.validate_and_import_result(
            storage=storage, project_slug="acc-proj", workflow_id=wf_id, payload=bad_chk
        )
    with pytest.raises(ReviewPackageError, match="does not match"):
        gen.validate_and_import_result(
            storage=storage, project_slug="acc-proj", workflow_id="other-wf", payload=payload
        )

    # Import succeeds as UNVERIFIED (not accepted / not approved)
    env1 = gen.validate_and_import_result(
        storage=storage, project_slug="acc-proj", workflow_id=wf_id, payload=payload
    )
    assert env1.review_state == "review_result_imported_unverified"
    assert env1.verified_by_operator is False
    assert env1.accepted is False
    assert env1.commercial_ready is False

    # Missing confirm_operator_reviewed=True rejected
    with pytest.raises(ReviewPackageError, match="confirm_operator_reviewed=true"):
        gen.accept_review_result(
            storage=storage,
            project_slug="acc-proj",
            workflow_id=wf_id,
            request=ReviewAcceptanceRequest(
                review_result_id=env1.review_result_id,
                review_package_checksum=manifest.package_sha256,
                operator_id="alice@org",
                confirm_operator_reviewed=False,
            ),
        )

    # Explicit operator acceptance succeeds & preserves history across multiple imports
    acc = gen.accept_review_result(
        storage=storage,
        project_slug="acc-proj",
        workflow_id=wf_id,
        request=ReviewAcceptanceRequest(
            review_result_id=env1.review_result_id,
            review_package_checksum=manifest.package_sha256,
            operator_id="alice@org",
            confirm_operator_reviewed=True,
        ),
    )
    assert acc.operator_id == "alice@org"
    assert acc.commercial_ready is False
    assert acc.release_ready is False

    # Second import preserves earlier import & acceptance history
    gen.validate_and_import_result(
        storage=storage,
        project_slug="acc-proj",
        workflow_id=wf_id,
        payload=dict(payload, review_status="needs_revision"),
    )
    hist = json.loads(
        storage.read_file(
            "acc-proj", gen.scoped_path(wf_id, gen.HISTORY_NAME, export_version=1)
        ).decode("utf-8")
    )
    assert [h["event_type"] for h in hist] == ["imported", "accepted", "imported"]


@pytest.mark.asyncio
async def test_two_workflow_isolation_download_integrity_and_e2e_apis(tmp_path: Path) -> None:
    """Two workflows in one project stay isolated; modified artifacts fail download integrity."""
    db_url = f"sqlite:///{tmp_path / 'e2e_iso.db'}"
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = tmp_path / "e2e_iso_ckpt.sqlite"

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

    batch_toggle = {"dataset": "A"}

    def _transport() -> httpx.MockTransport:
        def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            prompt_text = json.dumps(body.get("messages", []))
            if "needs_clarification" in prompt_text or "recommended_schema_id" in prompt_text:
                content = json.dumps(
                    {
                        "needs_clarification": False,
                        "clarification_questions": [],
                        "recommended_schema_id": "qa-pairs",
                        "recommended_template_id": "qa-pairs",
                        "stages": [
                            {"name": "synthesizer", "objective": "gen", "expected_output": "qa"}
                        ],
                    }
                )
            elif "unresolved_licensing_questions" in prompt_text:
                content = json.dumps(
                    {
                        "sources": [
                            {
                                "configured_identifier": "local-notes",
                                "name": "Local Notes",
                                "identifier": "local-notes",
                                "license_status": "MIT",
                                "suitability": "high",
                            }
                        ],
                        "unresolved_licensing_questions": [],
                        "gaps": [],
                    }
                )
            elif "review_status" in prompt_text:
                content = json.dumps(
                    {
                        "review_status": "passed",
                        "findings": [],
                        "licensing_concerns": [],
                        "coverage_gaps": [],
                    }
                )
            elif batch_toggle["dataset"] == "A":
                content = json.dumps(
                    {
                        "records": [
                            {
                                "record_id": "a-1",
                                "question": "Dataset A question one?",
                                "answer": "Dataset A answer one.",
                                "category": "alpha",
                                "origin": "synthetic",
                            },
                            {
                                "record_id": "a-2",
                                "question": "Dataset A question one?",
                                "answer": "Dataset A answer one.",
                                "category": "alpha",
                                "origin": "synthetic",
                            },
                        ]
                    }
                )
            else:
                content = json.dumps(
                    {
                        "records": [
                            {
                                "record_id": "b-1",
                                "question": "Dataset B distinct question?",
                                "answer": "Dataset B distinct answer.",
                                "category": "beta",
                                "origin": "synthetic",
                            },
                            {
                                "record_id": "b-2",
                                "question": "Dataset B second question?",
                                "answer": "Dataset B second answer.",
                                "category": "beta",
                                "origin": "synthetic",
                            },
                        ]
                    }
                )
            return httpx.Response(200, json={"message": {"content": content}})

        return httpx.MockTransport(handler)

    def _router_factory() -> ModelRouter:
        ollama = OllamaProvider(
            default_model="llama3.1:8b",
            client=httpx.AsyncClient(transport=_transport()),
        )
        return ModelRouter(settings=settings, providers={ollama.provider_name: ollama})

    worker = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        model_router_factory=_router_factory,
        checkpoint_db_path=ckpt_path,
    )
    app = create_app(worker=worker)
    storage_svc = StorageService(LocalStorage(projects_dir))

    def _override_db():
        with session_factory() as db:
            yield db

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage_service] = lambda: storage_svc
    app.dependency_overrides[get_workflow_worker] = lambda: worker
    app.dependency_overrides[get_workflow_service] = lambda: WorkflowService(
        db=next(_override_db()), worker=worker
    )
    app.dependency_overrides[get_artifact_service] = lambda: ArtifactService(
        db=next(_override_db()), storage=storage_svc
    )

    with TestClient(app) as client:
        authenticate_client_as_admin(client, session_factory)
        proj = client.post("/api/v1/projects", json={"name": "IsoProj", "category": "qa"}).json()
        spec_a = client.post(
            f"/api/v1/projects/{proj['id']}/specifications",
            json={
                "dataset_name": "Dataset A",
                "dataset_type": "qa-pairs",
                "description": "Workflow A spec",
                "target_size": 2,
            },
        ).json()
        spec_b = client.post(
            f"/api/v1/projects/{proj['id']}/specifications",
            json={
                "dataset_name": "Dataset B",
                "dataset_type": "qa-pairs",
                "description": "Workflow B spec",
                "target_size": 2,
            },
        ).json()

        # Run Workflow A
        batch_toggle["dataset"] = "A"
        wf_a = client.post(
            f"/api/v1/projects/{proj['id']}/workflows",
            json={"specification_id": spec_a["id"]},
        ).json()["id"]
        for _ in range(100):
            d = client.get(f"/api/v1/workflows/{wf_a}").json()
            if d["status"] not in ("pending", "running"):
                break
            await asyncio.sleep(0.05)
        assert d["status"] in ("completed", "completed_with_warnings")

        a_val_before = storage_svc.read_file(
            proj["slug"], f"workflows/{wf_a}/04_quality/validation_report.json"
        )
        a_jsonl_before = storage_svc.read_file(
            proj["slug"], f"workflows/{wf_a}/07_packaging/v1/jsonl/dataset.jsonl"
        )

        # Run Workflow B under the SAME project
        batch_toggle["dataset"] = "B"
        wf_b = client.post(
            f"/api/v1/projects/{proj['id']}/workflows",
            json={"specification_id": spec_b["id"]},
        ).json()["id"]
        for _ in range(100):
            d_b = client.get(f"/api/v1/workflows/{wf_b}").json()
            if d_b["status"] not in ("pending", "running"):
                break
            await asyncio.sleep(0.05)
        assert d_b["status"] in ("completed", "completed_with_warnings")

        # Workflow A files are byte-for-byte unchanged
        assert (
            storage_svc.read_file(
                proj["slug"], f"workflows/{wf_a}/04_quality/validation_report.json"
            )
            == a_val_before
        )
        assert (
            storage_svc.read_file(
                proj["slug"], f"workflows/{wf_a}/07_packaging/v1/jsonl/dataset.jsonl"
            )
            == a_jsonl_before
        )

        # Workflow APIs return only their own reports & artifacts
        q_a = client.get(f"/api/v1/workflows/{wf_a}/quality").json()
        q_b = client.get(f"/api/v1/workflows/{wf_b}/quality").json()
        assert q_a["validation_report"]["dataset_name"] == "Dataset A"
        assert q_b["validation_report"]["dataset_name"] == "Dataset B"
        assert q_a["deduplication_report"]["metrics"]["accepted_record_count"] == 1
        assert q_b["deduplication_report"]["metrics"]["accepted_record_count"] == 2

        # Project artifact explorer lists both workflows' artifacts distinctly
        all_arts = client.get(f"/api/v1/projects/{proj['id']}/artifacts").json()
        wf_ids_in_arts = {a["workflow_run_id"] for a in all_arts}
        assert wf_ids_in_arts == {wf_a, wf_b}

        # Parquet verification for Workflow B
        pq_b = (
            projects_dir
            / proj["slug"]
            / f"workflows/{wf_b}/07_packaging/v1/parquet/dataset.parquet"
        )
        assert pq.read_table(str(pq_b)).num_rows == 2

        # Review import -> unverified, then explicit acceptance -> review_accepted
        exp_a = client.get(f"/api/v1/workflows/{wf_a}/exports").json()
        assert exp_a["review_state"] == "review_pending"
        imp_resp = client.post(
            f"/api/v1/workflows/{wf_a}/review-result",
            json={
                "workflow_id": wf_a,
                "dataset_name": "Dataset A",
                "review_status": "approved",
                "findings": [],
                "severity": "info",
                "affected_record_ids": [],
                "recommended_actions": [],
                "reviewer_type": "chatgpt_independent",
                "reviewed_at": "2026-12-02T12:00:00Z",
                "review_package_checksum": exp_a["review_package_checksum"],
                "review_performed": True,
            },
        )
        assert imp_resp.status_code == 200
        assert imp_resp.json()["review_state"] == "review_result_imported_unverified"
        assert client.get(f"/api/v1/workflows/{wf_a}/exports").json()["review_state"] == (
            "review_result_imported_unverified"
        )

        acc_resp = client.post(
            f"/api/v1/workflows/{wf_a}/review-accept",
            json={
                "review_result_id": imp_resp.json()["review_result_id"],
                "review_package_checksum": exp_a["review_package_checksum"],
                "operator_id": "qa-lead@org",
                "confirm_operator_reviewed": True,
            },
        )
        assert acc_resp.status_code == 200
        assert client.get(f"/api/v1/workflows/{wf_a}/exports").json()["review_state"] == (
            "review_accepted"
        )

        # Artifact download integrity: normal succeeds, modified file fails with 409
        a_jsonl_art = next(
            a
            for a in all_arts
            if a["workflow_run_id"] == wf_a
            and a["relative_path"] == f"workflows/{wf_a}/07_packaging/v1/jsonl/dataset.jsonl"
        )
        ok_dl = client.get(f"/api/v1/artifacts/{a_jsonl_art['id']}/download")
        assert ok_dl.status_code == 200
        assert hashlib.sha256(ok_dl.content).hexdigest() == a_jsonl_art["sha256_checksum"]

        tampered_path = projects_dir / proj["slug"] / a_jsonl_art["relative_path"]
        tampered_path.write_text('{"tampered": true}\n', encoding="utf-8")
        bad_dl = client.get(f"/api/v1/artifacts/{a_jsonl_art['id']}/download")
        assert bad_dl.status_code == 409

        # Forbidden .db artifact download blocked with 403
        with session_factory() as db:
            bad_art = DatasetArtifact(
                project_id=uuid.UUID(proj["id"]),
                workflow_run_id=uuid.UUID(wf_a),
                artifact_type=ArtifactType.RELEASE,
                artifact_format="sqlite",
                relative_path="adb.db",
                filename="adb.db",
                mime_type="application/octet-stream",
                file_size=1,
                sha256_checksum="a" * 64,
            )
            db.add(bad_art)
            db.commit()
            bad_art_id = str(bad_art.id)
        assert client.get(f"/api/v1/artifacts/{bad_art_id}/download").status_code == 403


def test_export_spec_digest_and_versioned_review_packages(tmp_path: Path) -> None:
    """Any material spec change creates a new version & independent review package."""
    projects_dir = tmp_path / "projects"
    storage = StorageService(LocalStorage(projects_dir))
    storage.create_project_workspace("spec-digest")
    reg = SchemaRegistry(Settings().resolved_schemas_dir)
    schema = reg.load_schema("qa-pairs")
    records = _sample_records()
    wf_id = "wf-digest"
    _seed_mandatory_reports(
        storage=storage,
        project_slug="spec-digest",
        workflow_id=wf_id,
        schema_reg=reg,
        records=records,
    )

    svc = ExportService()
    base_kwargs = {
        "storage": storage,
        "project_id": "p1",
        "project_slug": "spec-digest",
        "workflow_id": wf_id,
        "dataset_name": "DigestDS",
        "dataset_type": "qa-pairs",
        "description": "Original description",
        "schema": schema,
        "records": records,
        "splits": {"train": [records[0]], "test": [records[1]]},
        "provenance_summary": {"synthetic": 1, "sourced": 1},
    }

    r1 = svc.export_dataset(**base_kwargs)  # type: ignore[arg-type]
    assert r1.export_version == 1

    # Identical spec reuses v1
    r1_same = svc.export_dataset(**base_kwargs)  # type: ignore[arg-type]
    assert r1_same.export_version == 1

    # Changed schema -> v2
    schema_v2 = schema.model_copy(update={"description": "Changed schema desc"})
    r2 = svc.export_dataset(**{**base_kwargs, "schema": schema_v2})  # type: ignore[arg-type]
    assert r2.export_version == 2

    # Changed split contents -> v3
    r3 = svc.export_dataset(
        **{**base_kwargs, "splits": {"train": [records[1]], "test": [records[0]]}}  # type: ignore[arg-type]
    )
    assert r3.export_version == 3

    # Changed provenance -> v4
    r4 = svc.export_dataset(
        **{**base_kwargs, "provenance_summary": {"synthetic": 2, "sourced": 0}}  # type: ignore[arg-type]
    )
    assert r4.export_version == 4

    # Changed dataset card description -> v5
    r5 = svc.export_dataset(
        **{**base_kwargs, "description": "Updated description"}  # type: ignore[arg-type]
    )
    assert r5.export_version == 5

    # Pinned v1 with changed spec raises ExportConflictError
    with pytest.raises(ExportConflictError):
        svc.export_dataset(
            **{**base_kwargs, "export_version": 1, "description": "Conflict"}  # type: ignore[arg-type]
        )

    # Both v1 and v2 review ZIPs exist independently with distinct checksums
    assert r1.review_package_path is not None and r2.review_package_path is not None
    assert r1.review_package_path != r2.review_package_path
    assert r1.review_package_checksum != r2.review_package_checksum

    # Importing v1 result against v2 checksum must fail; importing against v1 succeeds
    gen = ReviewPackageGenerator()
    v1_payload = {
        "workflow_id": wf_id,
        "export_version": 1,
        "dataset_name": "DigestDS",
        "review_status": "approved",
        "findings": [],
        "severity": "info",
        "affected_record_ids": [],
        "recommended_actions": [],
        "reviewer_type": "chatgpt_independent",
        "reviewed_at": "2026-12-02T12:00:00Z",
        "review_package_checksum": r2.review_package_checksum,
        "review_performed": True,
    }
    with pytest.raises(ReviewPackageError, match="checksum mismatch"):
        gen.validate_and_import_result(
            storage=storage, project_slug="spec-digest", workflow_id=wf_id, payload=v1_payload
        )

    v1_payload["review_package_checksum"] = r1.review_package_checksum
    env1 = gen.validate_and_import_result(
        storage=storage, project_slug="spec-digest", workflow_id=wf_id, payload=v1_payload
    )
    assert env1.export_version == 1
    gen.accept_review_result(
        storage=storage,
        project_slug="spec-digest",
        workflow_id=wf_id,
        request=ReviewAcceptanceRequest(
            export_version=1,
            review_result_id=env1.review_result_id,
            review_package_checksum=str(r1.review_package_checksum),
            operator_id="alice",
            confirm_operator_reviewed=True,
        ),
    )

    # Accepting v1 does NOT create acceptance for v2
    with pytest.raises(ReviewPackageError, match="not found in history"):
        gen.accept_review_result(
            storage=storage,
            project_slug="spec-digest",
            workflow_id=wf_id,
            request=ReviewAcceptanceRequest(
                export_version=2,
                review_result_id=env1.review_result_id,
                review_package_checksum=str(r1.review_package_checksum),
                operator_id="alice",
                confirm_operator_reviewed=True,
            ),
        )


@pytest.mark.asyncio
async def test_fallback_exporter_workflow_isolation(tmp_path: Path) -> None:
    """Two fallback ExporterAgent calls under the same project stay workflow-isolated."""
    storage = StorageService(LocalStorage(tmp_path / "projects"))
    storage.create_project_workspace("fallback-proj")
    ctx = AgentExecutionContext(storage_service=storage)
    agent = ExporterAgent()

    res_a = await agent.run(
        ExporterInput(
            project_slug="fallback-proj",
            workflow_id="wf-fallback-a",
            dataset_name="Fallback A",
            schema_id="qa-pairs",
            record_count=1,
            validation_passed=True,
            review_status="passed",
        ),
        ctx,
    )
    res_b = await agent.run(
        ExporterInput(
            project_slug="fallback-proj",
            workflow_id="wf-fallback-b",
            dataset_name="Fallback B",
            schema_id="qa-pairs",
            record_count=2,
            validation_passed=True,
            review_status="passed",
        ),
        ctx,
    )
    assert res_a.output is not None and res_b.output is not None
    assert (
        res_a.output.manifest_path
        == "workflows/wf-fallback-a/07_packaging/export_handoff_manifest.json"
    )
    assert (
        res_b.output.manifest_path
        == "workflows/wf-fallback-b/07_packaging/export_handoff_manifest.json"
    )
    man_a = json.loads(storage.read_file("fallback-proj", res_a.output.manifest_path))
    man_b = json.loads(storage.read_file("fallback-proj", res_b.output.manifest_path))
    assert man_a["dataset_name"] == "Fallback A"
    assert man_b["dataset_name"] == "Fallback B"


def test_parquet_numeric_roundtrip_and_precision_guards(tmp_path: Path) -> None:
    """Verify int64, float64 logical numeric equivalence, bool rejection & precision guards."""
    storage = StorageService(LocalStorage(tmp_path / "projects"))
    storage.create_project_workspace("num-pq")
    schema = DatasetSchemaDefinition(
        schema_id="numtest",
        version="v1",
        title="Numeric",
        description="Numeric Parquet test",
        fields=[
            SchemaFieldSpec(name="record_id", field_type="string", required=True),
            SchemaFieldSpec(name="num_val", field_type="number", required=False, nullable=True),
            SchemaFieldSpec(name="int_val", field_type="integer", required=False, nullable=True),
        ],
    )
    exporter = ParquetExporter()

    # Valid: int in number field (42 -> 42.0), float, large int64, mixed inferred numeric, null
    info = exporter.export_records(
        storage=storage,
        project_slug="num-pq",
        schema=schema,
        records=[
            {"record_id": "1", "num_val": 42, "int_val": 2**62, "extra_num": 10},
            {"record_id": "2", "num_val": 3.5, "int_val": -100, "extra_num": 2.5},
            {"record_id": "3", "num_val": None, "int_val": None, "extra_num": None},
        ],
        relative_path="07_packaging/parquet/num_ok.parquet",
    )
    assert info.verified is True

    # Boolean in integer or number field must be rejected
    with pytest.raises(ExportEngineError, match="cannot encode bool"):
        exporter.export_records(
            storage=storage,
            project_slug="num-pq",
            schema=schema,
            records=[{"record_id": "bad-bool", "num_val": True, "int_val": 1}],
            relative_path="07_packaging/parquet/bad_bool.parquet",
        )

    # Large int losing precision in float64 must be rejected
    with pytest.raises(ExportEngineError, match="loses precision"):
        exporter.export_records(
            storage=storage,
            project_slug="num-pq",
            schema=schema,
            records=[{"record_id": "bad-prec", "num_val": (2**60) + 1, "int_val": 1}],
            relative_path="07_packaging/parquet/bad_prec.parquet",
        )

    # Out-of-bounds int64 must be rejected
    with pytest.raises(ExportEngineError, match="exceeds lossless int64"):
        exporter.export_records(
            storage=storage,
            project_slug="num-pq",
            schema=schema,
            records=[{"record_id": "bad-i64", "num_val": 1.0, "int_val": 2**63 + 5}],
            relative_path="07_packaging/parquet/bad_i64.parquet",
        )


def test_concurrent_export_version_reservation_and_recovery(tmp_path: Path) -> None:
    """Verify atomic reservation under concurrent identical, differing, failing, and stale runs."""
    import threading
    from datetime import datetime, timedelta, timezone

    projects_dir = tmp_path / "projects"
    storage = StorageService(LocalStorage(projects_dir))
    storage.create_project_workspace("conc-proj")
    reg = SchemaRegistry(Settings().resolved_schemas_dir)
    schema = reg.load_schema("qa-pairs")
    recs_a = _sample_records()
    recs_b = [recs_a[0]]
    svc = ExportService()

    # 1. Two concurrent identical requests converge on v1
    barrier = threading.Barrier(2)
    results: list[object] = []
    errors: list[Exception] = []

    def _run_identical() -> None:
        try:
            barrier.wait(timeout=3.0)
            res = svc.export_dataset(
                storage=storage,
                project_id="p1",
                project_slug="conc-proj",
                workflow_id="wf-c1",
                dataset_name="ConcDS",
                dataset_type="qa-pairs",
                schema=schema,
                records=recs_a,  # type: ignore[arg-type]
                include_review_package=False,
            )
            results.append(res)
        except Exception as exc:
            errors.append(exc)

    t1 = threading.Thread(target=_run_identical)
    t2 = threading.Thread(target=_run_identical)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    assert not errors
    assert len(results) == 2
    assert {r.export_version for r in results} == {1}  # type: ignore[attr-defined]

    # 2. Two concurrent different requests claim distinct versions (v1 and v2)
    barrier2 = threading.Barrier(2)
    diff_versions: list[int] = []
    diff_errors: list[Exception] = []

    def _run_diff(recs: list[dict[str, object]]) -> None:
        try:
            barrier2.wait(timeout=3.0)
            res = svc.export_dataset(
                storage=storage,
                project_id="p1",
                project_slug="conc-proj",
                workflow_id="wf-c2",
                dataset_name="ConcDS2",
                dataset_type="qa-pairs",
                schema=schema,
                records=recs,  # type: ignore[arg-type]
                include_review_package=False,
            )
            diff_versions.append(res.export_version)
        except Exception as exc:
            diff_errors.append(exc)

    td1 = threading.Thread(target=_run_diff, args=(recs_a,))
    td2 = threading.Thread(target=_run_diff, args=(recs_b,))
    td1.start()
    td2.start()
    td1.join(timeout=5.0)
    td2.join(timeout=5.0)
    assert not diff_errors
    assert sorted(diff_versions) == [1, 2]

    # 3. Same pinned version concurrently with different content -> one succeeds, one conflicts
    entered_reserve = threading.Event()
    release_reserve = threading.Event()
    pin_outcomes: list[str] = []

    def _hold_after_reserve(_ver: int) -> None:
        entered_reserve.set()
        release_reserve.wait(timeout=3.0)

    def _pinned_first() -> None:
        try:
            svc.export_dataset(
                storage=storage,
                project_id="p1",
                project_slug="conc-proj",
                workflow_id="wf-c3",
                dataset_name="ConcPin",
                dataset_type="qa-pairs",
                export_version=1,
                schema=schema,
                records=recs_a,  # type: ignore[arg-type]
                include_review_package=False,
                after_reserve_hook=_hold_after_reserve,
            )
            pin_outcomes.append("ok")
        except Exception as exc:
            pin_outcomes.append(type(exc).__name__)

    tp1 = threading.Thread(target=_pinned_first)
    tp1.start()
    assert entered_reserve.wait(timeout=3.0)

    with pytest.raises(ExportConflictError):
        svc.export_dataset(
            storage=storage,
            project_id="p1",
            project_slug="conc-proj",
            workflow_id="wf-c3",
            dataset_name="ConcPin",
            dataset_type="qa-pairs",
            export_version=1,
            schema=schema,
            records=recs_b,  # type: ignore[arg-type]
            include_review_package=False,
        )
    release_reserve.set()
    tp1.join(timeout=5.0)
    assert pin_outcomes == ["ok"]

    # 4. Failing after reservation cleans up reservation so retry succeeds
    with (
        patch.object(ParquetExporter, "export_with_splits", side_effect=RuntimeError("boom")),
        pytest.raises(RuntimeError, match="boom"),
    ):
        svc.export_dataset(
            storage=storage,
            project_id="p1",
            project_slug="conc-proj",
            workflow_id="wf-c4",
            dataset_name="ConcFail",
            dataset_type="qa-pairs",
            schema=schema,
            records=recs_a,  # type: ignore[arg-type]
            include_review_package=False,
        )
    assert not (
        projects_dir / "conc-proj" / "workflows/wf-c4/07_packaging/.v1.reservation"
    ).exists()
    retry_ok = svc.export_dataset(
        storage=storage,
        project_id="p1",
        project_slug="conc-proj",
        workflow_id="wf-c4",
        dataset_name="ConcFail",
        dataset_type="qa-pairs",
        schema=schema,
        records=recs_a,  # type: ignore[arg-type]
        include_review_package=False,
    )
    assert retry_ok.export_version == 1

    # 5. Abandoned expired reservation is recovered safely while completed v1 stays intact
    abandoned_res = (
        projects_dir / "conc-proj" / "workflows/wf-c5/07_packaging/.v1.reservation"
    )
    abandoned_dir = projects_dir / "conc-proj" / "workflows/wf-c5/07_packaging/v1"
    abandoned_dir.mkdir(parents=True, exist_ok=True)
    (abandoned_dir / "stale.tmp").write_text("partial", encoding="utf-8")
    abandoned_res.write_text(
        json.dumps(
            {
                "owner": "crashed",
                "content_digest": "other",
                "created_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
                "expires_at": (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    recovered = svc.export_dataset(
        storage=storage,
        project_id="p1",
        project_slug="conc-proj",
        workflow_id="wf-c5",
        dataset_name="ConcRec",
        dataset_type="qa-pairs",
        schema=schema,
        records=recs_a,  # type: ignore[arg-type]
        include_review_package=False,
    )
    assert recovered.export_version == 1
    assert not (abandoned_dir / "stale.tmp").exists()
    # Earlier completed wf-c4/v1 remained completely intact
    assert (
        projects_dir / "conc-proj" / "workflows/wf-c4/07_packaging/v1/export_manifest.json"
    ).is_file()


def test_reservation_lease_renewal_atomic_recovery_and_stale_cleanup(tmp_path: Path) -> None:
    """Verify lease renewal, single-winner atomic recovery, and owner-verified cleanup."""
    import threading
    import time
    from datetime import datetime, timedelta, timezone
    from unittest.mock import MagicMock

    projects_dir = tmp_path / "projects"
    storage = StorageService(LocalStorage(projects_dir))
    storage.create_project_workspace("lease-proj")
    reg = SchemaRegistry(Settings().resolved_schemas_dir)
    schema = reg.load_schema("qa-pairs")
    recs_a = _sample_records()
    recs_b = [recs_a[0]]
    svc = ExportService()

    # 1. Long-running export renews its short TTL lease so challenger cannot hijack v1
    entered_long = threading.Event()
    release_long = threading.Event()
    long_outcomes: list[str] = []

    def _hold_past_ttl(_ver: int) -> None:
        entered_long.set()
        release_long.wait(timeout=3.0)

    def _run_long() -> None:
        res = svc.export_dataset(
            storage=storage,
            project_id="p1",
            project_slug="lease-proj",
            workflow_id="wf-renew",
            dataset_name="RenewDS",
            dataset_type="qa-pairs",
            export_version=1,
            schema=schema,
            records=recs_a,  # type: ignore[arg-type]
            include_review_package=False,
            reservation_ttl_seconds=0.15,
            after_reserve_hook=_hold_past_ttl,
        )
        long_outcomes.append(f"v{res.export_version}")

    t_long = threading.Thread(target=_run_long)
    t_long.start()
    assert entered_long.wait(timeout=2.0)
    time.sleep(0.30)  # Exceed original 0.15s TTL while background renewer keeps lease alive
    with pytest.raises(ExportConflictError):
        svc.export_dataset(
            storage=storage,
            project_id="p1",
            project_slug="lease-proj",
            workflow_id="wf-renew",
            dataset_name="RenewDS",
            dataset_type="qa-pairs",
            export_version=1,
            schema=schema,
            records=recs_b,  # type: ignore[arg-type]
            include_review_package=False,
        )
    release_long.set()
    t_long.join(timeout=5.0)
    assert long_outcomes == ["v1"]

    # 2. Two recovery processes racing on one expired reservation -> exactly ONE wins
    race_res_path = (
        projects_dir / "lease-proj" / "workflows/wf-race/07_packaging/.v1.reservation"
    )
    race_res_path.parent.mkdir(parents=True, exist_ok=True)
    race_res_path.write_text(
        json.dumps(
            {
                "owner": "dead-owner",
                "content_digest": "stale-digest",
                "created_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
                "expires_at": (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    race_barrier = threading.Barrier(2)
    race_wins: list[str] = []
    race_conflicts: list[str] = []

    def _race_recover(tag: str) -> None:
        race_barrier.wait(timeout=2.0)
        try:
            svc._reserve_target_version(
                storage=storage,
                project_slug="lease-proj",
                packaging_root="workflows/wf-race/07_packaging",
                requested_version=1,
                content_digest=f"digest-{tag}",
                reservation_ttl_seconds=10.0,
            )
            race_wins.append(tag)
        except ExportConflictError:
            race_conflicts.append(tag)

    tr1 = threading.Thread(target=_race_recover, args=("r1",))
    tr2 = threading.Thread(target=_race_recover, args=("r2",))
    tr1.start()
    tr2.start()
    tr1.join(timeout=5.0)
    tr2.join(timeout=5.0)
    assert len(race_wins) == 1
    assert len(race_conflicts) == 1

    # 3. Stale owner failing cannot delete a newer owner's reservation or directory
    stale_res_rel = "workflows/wf-stale/07_packaging/.v1.reservation"

    def _expire_and_takeover() -> None:
        res_file = projects_dir / "lease-proj" / stale_res_rel
        data = json.loads(res_file.read_text(encoding="utf-8"))
        data["expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        res_file.write_text(json.dumps(data), encoding="utf-8")
        # New owner recovers & completes v1
        new_res = svc.export_dataset(
            storage=storage,
            project_id="p1",
            project_slug="lease-proj",
            workflow_id="wf-stale",
            dataset_name="StaleDS",
            dataset_type="qa-pairs",
            export_version=1,
            schema=schema,
            records=recs_b,  # type: ignore[arg-type]
            include_review_package=False,
        )
        assert new_res.export_version == 1

    def _raise_in_hook(_ver: int) -> None:
        raise RuntimeError("simulated export failure")

    with pytest.raises(RuntimeError, match="simulated export failure"):
        svc.export_dataset(
            storage=storage,
            project_id="p1",
            project_slug="lease-proj",
            workflow_id="wf-stale",
            dataset_name="StaleDS",
            dataset_type="qa-pairs",
            export_version=1,
            schema=schema,
            records=recs_a,  # type: ignore[arg-type]
            include_review_package=False,
            after_reserve_hook=_raise_in_hook,
            before_cleanup_hook=_expire_and_takeover,
        )
    # New owner's completed v1 manifest must still exist untouched
    assert (
        projects_dir / "lease-proj" / "workflows/wf-stale/07_packaging/v1/export_manifest.json"
    ).is_file()

    # 4. Non-LocalStorage backend fails closed
    non_local = StorageService(MagicMock())
    with pytest.raises(ExportEngineError, match="LocalStorage"):
        svc.export_dataset(
            storage=non_local,
            project_id="p1",
            project_slug="lease-proj",
            workflow_id="wf-nonlocal",
            dataset_name="NL",
            dataset_type="qa-pairs",
            schema=schema,
            records=recs_a,  # type: ignore[arg-type]
            include_review_package=False,
        )


def test_idempotent_late_review_package_generation_and_integrity(tmp_path: Path) -> None:
    """Exporting without review ZIP then later with include_review_package=True reuses v1."""
    projects_dir = tmp_path / "projects"
    storage = StorageService(LocalStorage(projects_dir))
    storage.create_project_workspace("late-rev")
    reg = SchemaRegistry(Settings().resolved_schemas_dir)
    schema = reg.load_schema("qa-pairs")
    records = _sample_records()
    wf_id = "wf-late"
    _seed_mandatory_reports(
        storage=storage,
        project_slug="late-rev",
        workflow_id=wf_id,
        schema_reg=reg,
        records=records,
    )
    svc = ExportService()

    # 1. First export with include_review_package=False
    r1 = svc.export_dataset(
        storage=storage,
        project_id="p1",
        project_slug="late-rev",
        workflow_id=wf_id,
        dataset_name="LateRevDS",
        dataset_type="qa-pairs",
        schema=schema,
        records=records,  # type: ignore[arg-type]
        include_review_package=False,
    )
    assert r1.export_version == 1
    assert r1.review_package_path is None
    assert r1.review_package_checksum is None

    # 2. Identical request with include_review_package=True reuses v1 and generates ZIP
    r2 = svc.export_dataset(
        storage=storage,
        project_id="p1",
        project_slug="late-rev",
        workflow_id=wf_id,
        dataset_name="LateRevDS",
        dataset_type="qa-pairs",
        schema=schema,
        records=records,  # type: ignore[arg-type]
        include_review_package=True,
    )
    assert r2.export_version == 1
    assert r2.review_package_path == (
        f"workflows/{wf_id}/07_packaging/v1/08_chatgpt_review/chatgpt_review_package.zip"
    )
    assert r2.review_package_checksum is not None
    assert r2.commercial_ready is False
    assert r2.release_ready is False

    # 3. Repeating the request verifies existing ZIP idempotently
    r3 = svc.export_dataset(
        storage=storage,
        project_id="p1",
        project_slug="late-rev",
        workflow_id=wf_id,
        dataset_name="LateRevDS",
        dataset_type="qa-pairs",
        schema=schema,
        records=records,  # type: ignore[arg-type]
        include_review_package=True,
    )
    assert r3.export_version == 1
    assert r3.review_package_checksum == r2.review_package_checksum

    # 4. Tampered existing ZIP is detected rather than silently overwritten
    zip_disk = projects_dir / "late-rev" / str(r2.review_package_path)
    zip_disk.write_bytes(b"not-a-valid-zip")
    with pytest.raises(ReviewPackageError):
        svc.export_dataset(
            storage=storage,
            project_id="p1",
            project_slug="late-rev",
            workflow_id=wf_id,
            dataset_name="LateRevDS",
            dataset_type="qa-pairs",
            schema=schema,
            records=records,  # type: ignore[arg-type]
            include_review_package=True,
        )

    # 5. Missing mandatory reports fail closed on late generation
    wf_missing = "wf-late-missing"
    r_no_rep = svc.export_dataset(
        storage=storage,
        project_id="p1",
        project_slug="late-rev",
        workflow_id=wf_missing,
        dataset_name="LateMissingDS",
        dataset_type="qa-pairs",
        schema=schema,
        records=records,  # type: ignore[arg-type]
        include_review_package=False,
    )
    assert r_no_rep.export_version == 1
    with pytest.raises(ReviewPackageError, match="Missing mandatory report"):
        svc.export_dataset(
            storage=storage,
            project_id="p1",
            project_slug="late-rev",
            workflow_id=wf_missing,
            dataset_name="LateMissingDS",
            dataset_type="qa-pairs",
            schema=schema,
            records=records,  # type: ignore[arg-type]
            include_review_package=True,
            require_mandatory_reports_for_review=True,
        )
    assert not (
        projects_dir
        / "late-rev"
        / f"workflows/{wf_missing}/07_packaging/v1/08_chatgpt_review/chatgpt_review_package.zip"
    ).exists()


def test_lease_renewal_failure_fencing_and_newer_owner_protection(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Renewer failures, unexpected death, and ownership loss abort exports safely."""
    import threading
    import time
    from collections.abc import Iterator
    from contextlib import contextmanager
    from datetime import datetime, timedelta, timezone

    from app.exporting import _immutable as imm_mod
    from app.exporting import export_service as svc_mod
    from app.exporting._immutable import atomic_version_lock, write_bytes_atomic
    from app.exporting.export_service import ExportService, _ReservationRenewer

    projects_dir = tmp_path / "projects"
    storage = StorageService(LocalStorage(projects_dir))
    storage.create_project_workspace("health-proj")
    schema = SchemaRegistry(Settings().resolved_schemas_dir).load_schema("qa-pairs")
    records = _sample_records()

    # 1. Renewal lock timeout -> check_health() raises ExportEngineError
    res_rel_1 = "workflows/wf-timeout/07_packaging/.v1.reservation"
    lock_rel_1 = "workflows/wf-timeout/07_packaging/.v1.lease.lock"
    write_bytes_atomic(
        storage=storage,
        project_slug="health-proj",
        relative_path=res_rel_1,
        data=json.dumps(
            {
                "owner": "owner-1",
                "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=10)).isoformat(),
            }
        ).encode("utf-8"),
    )

    @contextmanager
    def _timeout_lock(**kwargs: object) -> Iterator[None]:
        raise ExportEngineError("Timed out waiting for atomic reservation lock")
        yield  # pragma: no cover

    monkeypatch.setattr(svc_mod, "atomic_version_lock", _timeout_lock)
    renewer_1 = _ReservationRenewer(
        storage=storage,
        project_slug="health-proj",
        res_rel=res_rel_1,
        lock_rel=lock_rel_1,
        owner_token="owner-1",
        ttl_seconds=0.15,
    )
    renewer_1.start()
    time.sleep(0.12)
    with pytest.raises(ExportEngineError, match="Timed out waiting"):
        renewer_1.check_health()
    with pytest.raises(ExportEngineError, match="Timed out waiting"):
        renewer_1.stop()
    monkeypatch.setattr(svc_mod, "atomic_version_lock", atomic_version_lock)

    # 2. Reservation file read failure -> check_health() raises ExportEngineError
    res_rel_2 = "workflows/wf-readfail/07_packaging/.v1.reservation"
    lock_rel_2 = "workflows/wf-readfail/07_packaging/.v1.lease.lock"
    # Intentionally do NOT create res_rel_2 so read_file fails
    renewer_2 = _ReservationRenewer(
        storage=storage,
        project_slug="health-proj",
        res_rel=res_rel_2,
        lock_rel=lock_rel_2,
        owner_token="owner-2",
        ttl_seconds=0.15,
    )
    renewer_2.start()
    time.sleep(0.12)
    with pytest.raises(ExportEngineError, match="Reservation lease renewal failed"):
        renewer_2.check_health()
    with pytest.raises(ExportEngineError, match="Reservation lease renewal failed"):
        renewer_2.stop()

    # 3. Reservation ownership changing while active -> check_health() raises ExportConflictError
    res_rel_3 = "workflows/wf-stolen/07_packaging/.v1.reservation"
    lock_rel_3 = "workflows/wf-stolen/07_packaging/.v1.lease.lock"
    write_bytes_atomic(
        storage=storage,
        project_slug="health-proj",
        relative_path=res_rel_3,
        data=json.dumps(
            {
                "owner": "new-owner",
                "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=10)).isoformat(),
            }
        ).encode("utf-8"),
    )
    renewer_3 = _ReservationRenewer(
        storage=storage,
        project_slug="health-proj",
        res_rel=res_rel_3,
        lock_rel=lock_rel_3,
        owner_token="owner-3",
        ttl_seconds=0.15,
    )
    renewer_3.start()
    time.sleep(0.12)
    with pytest.raises(ExportConflictError, match="ownership lost"):
        renewer_3.check_health()
    with pytest.raises(ExportConflictError, match="ownership lost"):
        renewer_3.stop()

    # 4. Renewal thread stopping unexpectedly -> check_health() raises ExportEngineError
    renewer_4 = _ReservationRenewer(
        storage=storage,
        project_slug="health-proj",
        res_rel=res_rel_1,
        lock_rel=lock_rel_1,
        owner_token="owner-1",
        ttl_seconds=5.0,
    )
    renewer_4._started = True
    renewer_4._thread = threading.Thread(target=lambda: None)
    renewer_4._thread.start()
    renewer_4._thread.join(timeout=2.0)
    with pytest.raises(ExportEngineError, match="stopped unexpectedly"):
        renewer_4.check_health()

    # 5 & 6. Export aborts on lease health failure AND newer owner's completed files survive
    svc = ExportService()
    wf_abort = "wf-abort-lease"
    res_disk = projects_dir / "health-proj" / f"workflows/{wf_abort}/07_packaging/.v1.reservation"
    newer_manifest = (
        projects_dir / "health-proj" / f"workflows/{wf_abort}/07_packaging/v1/export_manifest.json"
    )

    def _steal_reservation_and_complete(_ver: int) -> None:
        res_disk.write_text(
            json.dumps(
                {
                    "owner": "newer-owner",
                    "content_digest": "other",
                    "expires_at": (
                        datetime.now(timezone.utc) + timedelta(minutes=5)
                    ).isoformat(),
                }
            ),
            encoding="utf-8",
        )
        newer_manifest.parent.mkdir(parents=True, exist_ok=True)
        newer_manifest.write_text('{"export_version": 1, "owner": "newer"}', encoding="utf-8")
        time.sleep(0.12)  # allow renewer tick to observe ownership loss

    with pytest.raises(ExportEngineError):
        svc.export_dataset(
            storage=storage,
            project_id="p1",
            project_slug="health-proj",
            workflow_id=wf_abort,
            dataset_name="AbortDS",
            dataset_type="qa-pairs",
            export_version=1,
            schema=schema,
            records=records,  # type: ignore[arg-type]
            include_review_package=False,
            reservation_ttl_seconds=0.15,
            after_reserve_hook=_steal_reservation_and_complete,
        )

    assert newer_manifest.exists()
    assert json.loads(newer_manifest.read_text(encoding="utf-8"))["owner"] == "newer"
    assert json.loads(res_disk.read_text(encoding="utf-8"))["owner"] == "newer-owner"
    _ = imm_mod


def test_atomic_version_lock_crash_recovery_and_owner_fencing(tmp_path: Path) -> None:
    """Stale locks recover atomically; live locks and newer owners are never violated."""
    import threading
    import time
    from datetime import datetime, timedelta, timezone

    from app.exporting._immutable import atomic_version_lock, write_bytes_atomic
    from app.exporting.export_service import ExportService

    projects_dir = tmp_path / "projects"
    storage = StorageService(LocalStorage(projects_dir))
    storage.create_project_workspace("lock-proj")

    # 1 & 2. Simulated crashed process leaving a stale lock -> recovered & cleaned up
    stale_lock_rel = "workflows/wf-1/07_packaging/.v1.lease.lock"
    stale_lock_disk = projects_dir / "lock-proj" / stale_lock_rel
    stale_lock_disk.parent.mkdir(parents=True, exist_ok=True)
    stale_lock_disk.write_text(
        json.dumps(
            {
                "owner": "crashed-proc",
                "pid": 999999,
                "created_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
                "expires_at": (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    with atomic_version_lock(
        storage=storage,
        project_slug="lock-proj",
        lock_rel_path=stale_lock_rel,
        timeout_seconds=1.0,
        stale_after_seconds=10.0,
    ):
        lock_data = json.loads(stale_lock_disk.read_text(encoding="utf-8"))
        assert lock_data["owner"] != "crashed-proc"
    assert not stale_lock_disk.exists()

    # 3. Two threads racing to recover one stale lock -> exactly one wins
    race_lock_rel = "workflows/wf-race/07_packaging/.v1.lease.lock"
    race_lock_disk = projects_dir / "lock-proj" / race_lock_rel
    race_lock_disk.parent.mkdir(parents=True, exist_ok=True)
    race_lock_disk.write_text(
        json.dumps(
            {
                "owner": "crashed-race",
                "pid": 999998,
                "created_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
                "expires_at": (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    barrier = threading.Barrier(2)
    wins: list[str] = []
    failures: list[str] = []

    def _race(tag: str) -> None:
        barrier.wait(timeout=2.0)
        try:
            with atomic_version_lock(
                storage=storage,
                project_slug="lock-proj",
                lock_rel_path=race_lock_rel,
                timeout_seconds=0.12,
                stale_after_seconds=10.0,
            ):
                wins.append(tag)
                time.sleep(0.25)
        except ExportEngineError:
            failures.append(tag)

    t1 = threading.Thread(target=_race, args=("a",))
    t2 = threading.Thread(target=_race, args=("b",))
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)
    assert len(wins) == 1
    assert len(failures) == 1

    # 4. Live lock is never reclaimed
    live_lock_rel = "workflows/wf-live/07_packaging/.v1.lease.lock"
    live_lock_disk = projects_dir / "lock-proj" / live_lock_rel
    live_lock_disk.parent.mkdir(parents=True, exist_ok=True)
    live_lock_disk.write_text(
        json.dumps(
            {
                "owner": "live-owner",
                "pid": 12345,
                "created_at": datetime.now(timezone.utc).isoformat(),
                "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    with (
        pytest.raises(ExportEngineError, match="active owner='live-owner'"),
        atomic_version_lock(
            storage=storage,
            project_slug="lock-proj",
            lock_rel_path=live_lock_rel,
            timeout_seconds=0.08,
            stale_after_seconds=10.0,
        ),
    ):
        pass
    assert live_lock_disk.exists()
    assert json.loads(live_lock_disk.read_text(encoding="utf-8"))["owner"] == "live-owner"

    # 5. Stale owner exiting cannot remove a lock acquired by a newer owner
    swap_lock_rel = "workflows/wf-swap/07_packaging/.v1.lease.lock"
    swap_lock_disk = projects_dir / "lock-proj" / swap_lock_rel
    with atomic_version_lock(
        storage=storage,
        project_slug="lock-proj",
        lock_rel_path=swap_lock_rel,
        timeout_seconds=1.0,
        stale_after_seconds=10.0,
    ):
        swap_lock_disk.write_text(
            json.dumps(
                {
                    "owner": "newer-lock-owner",
                    "pid": 54321,
                    "created_at": datetime.now(timezone.utc).isoformat(),
                    "expires_at": (
                        datetime.now(timezone.utc) + timedelta(seconds=60)
                    ).isoformat(),
                }
            ),
            encoding="utf-8",
        )
    assert swap_lock_disk.exists()
    assert json.loads(swap_lock_disk.read_text(encoding="utf-8"))["owner"] == "newer-lock-owner"

    # 6. Failed lock transition leaves reservation and completed export intact
    svc = ExportService()
    schema = SchemaRegistry(Settings().resolved_schemas_dir).load_schema("qa-pairs")
    res = svc.export_dataset(
        storage=storage,
        project_id="p1",
        project_slug="lock-proj",
        workflow_id="wf-intact",
        dataset_name="IntactDS",
        dataset_type="qa-pairs",
        schema=schema,
        records=_sample_records(),  # type: ignore[arg-type]
        include_review_package=False,
    )
    intact_res_rel = "workflows/wf-intact/07_packaging/.v1.reservation"
    intact_lock_rel = "workflows/wf-intact/07_packaging/.v1.lease.lock"
    write_bytes_atomic(
        storage=storage,
        project_slug="lock-proj",
        relative_path=intact_res_rel,
        data=json.dumps(
            {
                "owner": "other-owner",
                "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat(),
            }
        ).encode("utf-8"),
    )
    write_bytes_atomic(
        storage=storage,
        project_slug="lock-proj",
        relative_path=intact_lock_rel,
        data=json.dumps(
            {
                "owner": "other-lock-owner",
                "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat(),
            }
        ).encode("utf-8"),
    )
    with (
        pytest.raises(ExportEngineError),
        atomic_version_lock(
            storage=storage,
            project_slug="lock-proj",
            lock_rel_path=intact_lock_rel,
            timeout_seconds=0.06,
        ),
    ):
        pass
    assert (projects_dir / "lock-proj" / res.manifest_path).exists()
    assert (projects_dir / "lock-proj" / intact_res_rel).exists()


def test_recovery_lock_takeover_race_and_fencing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Concurrent stale .recovering takeover has a single winner and fenced cleanup."""
    import hashlib
    import threading
    from datetime import datetime, timedelta, timezone

    from app.exporting import _immutable as imm_mod
    from app.exporting._immutable import (
        _acquire_recovery_lock,
        _unlink_if_owner,
        atomic_version_lock,
    )
    from app.exporting.export_service import ExportService

    projects_dir = tmp_path / "projects"
    storage = StorageService(LocalStorage(projects_dir))
    storage.create_project_workspace("rec-proj")
    packaging = projects_dir / "rec-proj" / "workflows/wf-rec/07_packaging"
    packaging.mkdir(parents=True, exist_ok=True)
    rec_lock = packaging / ".v1.lease.lock.recovering"

    # 1, 2, 3. Two threads race on the same stale .recovering lock -> single winner
    stale_rec_owner = "crashed-recoverer-1"
    rec_lock.write_text(
        json.dumps(
            {
                "owner": stale_rec_owner,
                "pid": 77777,
                "created_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
                "expires_at": (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(),
            }
        ),
        encoding="utf-8",
    )

    barrier = threading.Barrier(2)
    winners: list[str] = []
    losers: list[str] = []

    def _compete() -> None:
        barrier.wait(timeout=2.0)
        tok, _ = _acquire_recovery_lock(
            recovery_lock_path=rec_lock,
            stale_after_seconds=30.0,
        )
        if tok is not None:
            winners.append(tok)
        else:
            losers.append("lost")

    t1 = threading.Thread(target=_compete)
    t2 = threading.Thread(target=_compete)
    t1.start()
    t2.start()
    t1.join(timeout=5.0)
    t2.join(timeout=5.0)

    assert len(winners) == 1
    assert len(losers) == 1
    winner_tok = winners[0]
    on_disk = json.loads(rec_lock.read_text(encoding="utf-8"))
    assert on_disk["owner"] == winner_tok

    # 4. Stale recoverer's cleanup cannot remove the winner's live recovery lock
    _unlink_if_owner(rec_lock, stale_rec_owner)
    assert rec_lock.exists()
    assert json.loads(rec_lock.read_text(encoding="utf-8"))["owner"] == winner_tok
    _unlink_if_owner(rec_lock, winner_tok)
    assert not rec_lock.exists()

    # 5. Recovery transition failure leaves main lock and completed export intact
    svc = ExportService()
    schema = SchemaRegistry(Settings().resolved_schemas_dir).load_schema("qa-pairs")
    res = svc.export_dataset(
        storage=storage,
        project_id="p1",
        project_slug="rec-proj",
        workflow_id="wf-completed",
        dataset_name="CompletedDS",
        dataset_type="qa-pairs",
        schema=schema,
        records=_sample_records(),  # type: ignore[arg-type]
        include_review_package=False,
    )
    comp_pkg = projects_dir / "rec-proj" / "workflows/wf-completed/07_packaging"
    main_lock = comp_pkg / ".v1.lease.lock"
    comp_rec_lock = comp_pkg / ".v1.lease.lock.recovering"
    stale_main_owner = "crashed-main"
    stale_rec_owner_2 = "crashed-rec-2"
    main_lock.write_text(
        json.dumps(
            {
                "owner": stale_main_owner,
                "pid": 111,
                "created_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
                "expires_at": (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    comp_rec_lock.write_text(
        json.dumps(
            {
                "owner": stale_rec_owner_2,
                "pid": 222,
                "created_at": (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat(),
                "expires_at": (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    # Simulate an active takeover guard already held for stale_rec_owner_2
    guard_key = hashlib.sha256(f"owner:{stale_rec_owner_2}".encode()).hexdigest()[:16]
    guard_file = comp_pkg / f".v1.lease.lock.recovering.takeover.{guard_key}"
    guard_file.write_text(
        json.dumps(
            {
                "owner": "other-recoverer",
                "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat(),
            }
        ),
        encoding="utf-8",
    )
    with (
        pytest.raises(ExportEngineError, match="takeover already in progress"),
        atomic_version_lock(
            storage=storage,
            project_slug="rec-proj",
            lock_rel_path="workflows/wf-completed/07_packaging/.v1.lease.lock",
            timeout_seconds=0.06,
            stale_after_seconds=30.0,
        ),
    ):
        pass
    assert main_lock.exists()
    assert json.loads(main_lock.read_text(encoding="utf-8"))["owner"] == stale_main_owner
    assert (projects_dir / "rec-proj" / res.manifest_path).exists()
    _ = imm_mod


def test_renewer_shutdown_ordering_and_primary_exception_preservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Renewer must terminate before cleanup/release, and primary errors are preserved."""
    import threading
    import time
    from datetime import datetime, timedelta, timezone

    from app.exporting import export_service as svc_mod
    from app.exporting._immutable import write_bytes_atomic
    from app.exporting.export_service import ExportService, _ReservationRenewer

    projects_dir = tmp_path / "projects"
    storage = StorageService(LocalStorage(projects_dir))
    storage.create_project_workspace("shut-proj")
    schema = SchemaRegistry(Settings().resolved_schemas_dir).load_schema("qa-pairs")
    svc = ExportService()

    # 1, 2, 3, 4. Blocked renewer defers cleanup/release on timeout; unblocked completes cleanly
    entered_write = threading.Event()
    allow_write_finish = threading.Event()
    write_count = 0
    real_write_atomic = svc_mod.write_bytes_atomic

    def _blocking_write(**kwargs: object) -> None:
        nonlocal write_count
        write_count += 1
        entered_write.set()
        allow_write_finish.wait(timeout=5.0)
        real_write_atomic(**kwargs)  # type: ignore[arg-type]

    res_rel = "workflows/wf-block/07_packaging/.v1.reservation"
    lock_rel = "workflows/wf-block/07_packaging/.v1.lease.lock"
    write_bytes_atomic(
        storage=storage,
        project_slug="shut-proj",
        relative_path=res_rel,
        data=json.dumps(
            {
                "owner": "shut-owner",
                "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=10)).isoformat(),
            }
        ).encode("utf-8"),
    )
    monkeypatch.setattr(svc_mod, "write_bytes_atomic", _blocking_write)
    renewer = _ReservationRenewer(
        storage=storage,
        project_slug="shut-proj",
        res_rel=res_rel,
        lock_rel=lock_rel,
        owner_token="shut-owner",
        ttl_seconds=0.06,
    )
    renewer.start()
    assert entered_write.wait(timeout=2.0)

    # stop() fails closed while renewer thread is still alive
    with pytest.raises(ExportEngineError, match="did not terminate"):
        renewer.stop(timeout_seconds=0.05)
    assert renewer._thread.is_alive()

    # Allow blocked op to finish -> subsequent stop() succeeds & no further writes occur
    allow_write_finish.set()
    renewer.stop(timeout_seconds=2.0)
    assert not renewer._thread.is_alive()
    assert renewer._shutdown_acknowledged is True
    count_at_stop = write_count
    time.sleep(0.08)
    assert write_count == count_at_stop
    monkeypatch.setattr(svc_mod, "write_bytes_atomic", real_write_atomic)

    # 5. Primary export exception preserved when renewer stop() also fails; cleanup deferred
    entered_block_2 = threading.Event()
    allow_block_2 = threading.Event()
    cleanup_called = False

    def _blocking_write_2(**kwargs: object) -> None:
        if threading.current_thread() is not threading.main_thread():
            entered_block_2.set()
            allow_block_2.wait(timeout=5.0)
        real_write_atomic(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(svc_mod, "write_bytes_atomic", _blocking_write_2)
    orig_stop = _ReservationRenewer.stop

    def _short_stop(self: _ReservationRenewer, timeout_seconds: float = 0.05) -> None:
        orig_stop(self, timeout_seconds=0.05)

    monkeypatch.setattr(_ReservationRenewer, "stop", _short_stop)

    def _primary_fail(_ver: int) -> None:
        assert entered_block_2.wait(timeout=2.0)
        raise RuntimeError("primary export failure")

    def _mark_cleanup() -> None:
        nonlocal cleanup_called
        cleanup_called = True

    with pytest.raises(RuntimeError, match="primary export failure"):
        svc.export_dataset(
            storage=storage,
            project_id="p1",
            project_slug="shut-proj",
            workflow_id="wf-primary",
            dataset_name="PrimaryFailDS",
            dataset_type="qa-pairs",
            schema=schema,
            records=_sample_records(),  # type: ignore[arg-type]
            include_review_package=False,
            reservation_ttl_seconds=0.06,
            after_reserve_hook=_primary_fail,
            before_cleanup_hook=_mark_cleanup,
        )
    # Cleanup was deferred because renewer could not terminate!
    assert cleanup_called is False
    assert (
        projects_dir / "shut-proj" / "workflows/wf-primary/07_packaging/.v1.reservation"
    ).exists()
    allow_block_2.set()
    time.sleep(0.08)
    monkeypatch.setattr(_ReservationRenewer, "stop", orig_stop)
    monkeypatch.setattr(svc_mod, "write_bytes_atomic", real_write_atomic)

    # 6. Normal success and ordinary failure terminate renewer BEFORE release/cleanup
    events: list[str] = []
    real_stop = _ReservationRenewer.stop
    real_release = ExportService._release_if_owned
    real_cleanup = ExportService._cleanup_and_release_if_owned

    def _tracked_stop(self: _ReservationRenewer, timeout_seconds: float = 5.0) -> None:
        real_stop(self, timeout_seconds=timeout_seconds)
        assert not self._thread.is_alive()
        events.append("stop_done")

    @classmethod  # type: ignore[misc]
    def _tracked_release(cls: type[ExportService], **kwargs: object) -> None:
        events.append("release")
        real_release(**kwargs)  # type: ignore[arg-type]

    @classmethod  # type: ignore[misc]
    def _tracked_cleanup(cls: type[ExportService], **kwargs: object) -> None:
        events.append("cleanup")
        real_cleanup(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(_ReservationRenewer, "stop", _tracked_stop)
    monkeypatch.setattr(ExportService, "_release_if_owned", _tracked_release)
    monkeypatch.setattr(ExportService, "_cleanup_and_release_if_owned", _tracked_cleanup)

    # Normal success ordering
    svc.export_dataset(
        storage=storage,
        project_id="p1",
        project_slug="shut-proj",
        workflow_id="wf-ord-ok",
        dataset_name="OrderOkDS",
        dataset_type="qa-pairs",
        schema=schema,
        records=_sample_records(),  # type: ignore[arg-type]
        include_review_package=False,
    )
    assert events == ["stop_done", "release"]
    assert not (
        projects_dir / "shut-proj" / "workflows/wf-ord-ok/07_packaging/.v1.reservation"
    ).exists()

    # Ordinary failure ordering
    events.clear()
    with pytest.raises(RuntimeError, match="ordinary fail"):
        svc.export_dataset(
            storage=storage,
            project_id="p1",
            project_slug="shut-proj",
            workflow_id="wf-ord-fail",
            dataset_name="OrderFailDS",
            dataset_type="qa-pairs",
            schema=schema,
            records=_sample_records(),  # type: ignore[arg-type]
            include_review_package=False,
            after_reserve_hook=lambda _v: (_ for _ in ()).throw(RuntimeError("ordinary fail")),
        )
    assert events == ["stop_done", "cleanup"]
    assert not (
        projects_dir / "shut-proj" / "workflows/wf-ord-fail/07_packaging/.v1.reservation"
    ).exists()


def test_renewer_stop_propagates_recorded_failures_deterministically(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """stop() propagates recorded ExportEngineError/ExportConflictError and blocks late success."""
    import threading
    from datetime import datetime, timedelta, timezone

    from app.exporting import export_service as svc_mod
    from app.exporting._immutable import write_bytes_atomic
    from app.exporting.export_service import ExportService, _ReservationRenewer

    projects_dir = tmp_path / "projects"
    storage = StorageService(LocalStorage(projects_dir))
    storage.create_project_workspace("prop-proj")
    schema = SchemaRegistry(Settings().resolved_schemas_dir).load_schema("qa-pairs")

    # 1. Renewer records ExportEngineError, exits -> stop() propagates it & does not ack
    res_1 = "workflows/wf-err/07_packaging/.v1.reservation"
    lock_1 = "workflows/wf-err/07_packaging/.v1.lease.lock"
    err_recorded = threading.Event()
    orig_record = _ReservationRenewer._record_failure

    def _signal_record(self: _ReservationRenewer, exc: ExportEngineError) -> None:
        orig_record(self, exc)
        err_recorded.set()

    monkeypatch.setattr(_ReservationRenewer, "_record_failure", _signal_record)
    # Missing res_1 triggers ExportEngineError in _loop
    r1 = _ReservationRenewer(
        storage=storage,
        project_slug="prop-proj",
        res_rel=res_1,
        lock_rel=lock_1,
        owner_token="own-1",
        ttl_seconds=0.06,
    )
    r1.start()
    assert err_recorded.wait(timeout=2.0)
    r1._thread.join(timeout=2.0)
    assert not r1._thread.is_alive()
    with pytest.raises(ExportEngineError, match="Reservation lease renewal failed"):
        r1.stop()
    assert r1._shutdown_acknowledged is False

    # 2. Renewer records ExportConflictError (ownership loss), exits -> stop() preserves type
    res_2 = "workflows/wf-conflict/07_packaging/.v1.reservation"
    lock_2 = "workflows/wf-conflict/07_packaging/.v1.lease.lock"
    write_bytes_atomic(
        storage=storage,
        project_slug="prop-proj",
        relative_path=res_2,
        data=json.dumps(
            {
                "owner": "someone-else",
                "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat(),
            }
        ).encode("utf-8"),
    )
    err_recorded.clear()
    r2 = _ReservationRenewer(
        storage=storage,
        project_slug="prop-proj",
        res_rel=res_2,
        lock_rel=lock_2,
        owner_token="own-2",
        ttl_seconds=0.06,
    )
    r2.start()
    assert err_recorded.wait(timeout=2.0)
    r2._thread.join(timeout=2.0)
    assert not r2._thread.is_alive()
    with pytest.raises(ExportConflictError, match="ownership lost"):
        r2.stop()
    assert r2._shutdown_acknowledged is False
    monkeypatch.setattr(_ReservationRenewer, "_record_failure", orig_record)

    # 3. Failure occurring AFTER the final check_health() cannot return a successful ExportResult
    svc = ExportService()
    orig_verify = ExportService._verify_lease_health_and_ownership
    orig_stop = _ReservationRenewer.stop
    verify_calls = 0

    def _inject_late_conflict_before_stop(
        self: _ReservationRenewer, timeout_seconds: float = 5.0
    ) -> None:
        # Deterministically simulate renewer recording ownership loss right between
        # the final check_health() and stop().
        self._record_failure(
            ExportConflictError("Reservation ownership lost right before shutdown.")
        )
        orig_stop(self, timeout_seconds=timeout_seconds)

    @classmethod  # type: ignore[misc]
    def _count_verify(cls: type[ExportService], **kwargs: object) -> None:
        nonlocal verify_calls
        verify_calls += 1
        orig_verify(**kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(ExportService, "_verify_lease_health_and_ownership", _count_verify)
    monkeypatch.setattr(_ReservationRenewer, "stop", _inject_late_conflict_before_stop)

    with pytest.raises(ExportConflictError, match="ownership lost right before shutdown"):
        svc.export_dataset(
            storage=storage,
            project_id="p1",
            project_slug="prop-proj",
            workflow_id="wf-late-loss",
            dataset_name="LateLossDS",
            dataset_type="qa-pairs",
            schema=schema,
            records=_sample_records(),  # type: ignore[arg-type]
            include_review_package=False,
        )
    assert verify_calls >= 3  # final check_health passed, yet stop() blocked ExportResult

    monkeypatch.setattr(ExportService, "_verify_lease_health_and_ownership", orig_verify)
    monkeypatch.setattr(_ReservationRenewer, "stop", orig_stop)

    # 4. Terminated renewer with no recorded failure shuts down normally
    res_4 = "workflows/wf-clean/07_packaging/.v1.reservation"
    lock_4 = "workflows/wf-clean/07_packaging/.v1.lease.lock"
    write_bytes_atomic(
        storage=storage,
        project_slug="prop-proj",
        relative_path=res_4,
        data=json.dumps(
            {
                "owner": "own-4",
                "expires_at": (datetime.now(timezone.utc) + timedelta(seconds=30)).isoformat(),
            }
        ).encode("utf-8"),
    )
    r4 = _ReservationRenewer(
        storage=storage,
        project_slug="prop-proj",
        res_rel=res_4,
        lock_rel=lock_4,
        owner_token="own-4",
        ttl_seconds=5.0,
    )
    r4.start()
    r4.stop()
    assert not r4._thread.is_alive()
    assert r4._shutdown_acknowledged is True
    _ = svc_mod
