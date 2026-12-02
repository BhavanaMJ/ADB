"""Tests for JSONL, Parquet, Hugging Face, Dataset Cards, Review ZIP, and E2E APIs."""

import hashlib
import io
import json
import uuid
import zipfile
from pathlib import Path
from unittest.mock import patch

import httpx
import pyarrow.parquet as pq
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.api.artifacts import get_artifact_service
from app.api.workflows import get_workflow_service
from app.core.config import Settings, get_settings
from app.database.base import Base
from app.database.models import ArtifactType, DatasetArtifact
from app.database.session import create_db_engine, get_db
from app.exporting import (
    ExportFormat,
    ExportService,
    JsonlExporter,
    ParquetExporter,
    ParquetUnavailableError,
    ReviewPackageError,
    ReviewPackageGenerator,
    safe_extract_zip,
)
from app.llm import ModelRouter, OllamaProvider
from app.main import create_app
from app.registries import SchemaRegistry
from app.services.artifact_service import ArtifactService
from app.services.workflow_service import WorkflowService
from app.storage import LocalStorage, StorageService, get_storage_service
from app.storage.exceptions import InvalidSlugError, PathTraversalError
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


def test_exporters_roundtrip_missing_pyarrow_cleanup_and_traversal(tmp_path: Path) -> None:
    """Verify JSONL, Parquet, HuggingFace, DatasetCard, partial cleanup, and missing PyArrow."""
    projects_dir = tmp_path / "projects"
    storage = StorageService(LocalStorage(projects_dir))
    storage.create_project_workspace("exp-proj")
    reg = SchemaRegistry(Settings().resolved_schemas_dir)
    schema = reg.load_schema("qa-pairs")
    records = _sample_records()

    # 1. Missing PyArrow raises ParquetUnavailableError without silent fallback
    with (
        patch("app.exporting.parquet_exporter.importlib.import_module", side_effect=ImportError),
        pytest.raises(ParquetUnavailableError),
    ):
        ParquetExporter().export_records(
            storage=storage,
            project_slug="exp-proj",
            records=records,
            schema=schema,
        )

    # 2. Path traversal & invalid slug blocked
    with pytest.raises(InvalidSlugError):
        ExportService().export_dataset(
            storage=storage,
            project_id="p1",
            project_slug="../escape",
            workflow_id="w1",
            dataset_name="DS",
            dataset_type="qa-pairs",
            schema=schema,
            records=records,
        )
    with pytest.raises(PathTraversalError):
        JsonlExporter().export_records(
            storage=storage,
            project_slug="exp-proj",
            records=records,  # type: ignore[arg-type]
            relative_path="../escape.jsonl",
        )

    # 3. Full export with splits
    splits = {"train": [records[0]], "validation": [records[1]]}
    result = ExportService().export_dataset(
        storage=storage,
        project_id="p1",
        project_slug="exp-proj",
        workflow_id="w1",
        dataset_name="TestQA",
        dataset_type="qa-pairs",
        description="Deterministic export test",
        schema=schema,
        records=records,
        formats=[ExportFormat.JSONL, ExportFormat.PARQUET, ExportFormat.HUGGINGFACE],
        splits=splits,
        configured_sources=["local-spec"],
    )
    assert result.commercial_ready is False
    assert result.release_ready is False
    assert result.review_package_path == "08_chatgpt_review/chatgpt_review_package.zip"
    assert result.review_package_checksum is not None

    # Verify JSONL file opens and parses
    jsonl_bytes = storage.read_file("exp-proj", "07_packaging/jsonl/dataset.jsonl")
    jsonl_lines = jsonl_bytes.decode("utf-8").splitlines()
    assert len(jsonl_lines) == 2
    assert json.loads(jsonl_lines[0])["record_id"] == "rec-1"

    # Verify Parquet file opens via PyArrow and preserves schema & count
    pq_path = projects_dir / "exp-proj" / "07_packaging/parquet/dataset.parquet"
    table = pq.read_table(str(pq_path))
    assert table.num_rows == 2
    assert "question" in table.column_names

    # Verify Hugging Face directory structure
    hf_info = json.loads(
        storage.read_file("exp-proj", "07_packaging/huggingface/dataset_info.json")
    )
    assert hf_info["commercial_ready"] is False
    assert "train" in hf_info["splits"]
    assert "validation" in hf_info["splits"]
    assert b"## 23. Contact / Maintainer Information" in storage.read_file(
        "exp-proj", "07_packaging/README.md"
    )

    # 4. Partial export failure cleans up newly written files
    with (
        patch.object(ParquetExporter, "export_with_splits", side_effect=RuntimeError("disk full")),
        pytest.raises(RuntimeError, match="disk full"),
    ):
        storage.create_project_workspace("fail-proj")
        ExportService().export_dataset(
            storage=storage,
            project_id="p2",
            project_slug="fail-proj",
            workflow_id="w2",
            dataset_name="FailDS",
            dataset_type="qa-pairs",
            schema=schema,
            records=records,
        )
    assert not (projects_dir / "fail-proj" / "07_packaging/README.md").exists()
    assert not (projects_dir / "fail-proj" / "07_packaging/jsonl/dataset.jsonl").exists()


def test_review_package_security_and_checksum_verification(tmp_path: Path) -> None:
    """Verify ZIP contents, secret/DB exclusion, traversal protection, and checksum enforcement."""
    projects_dir = tmp_path / "projects"
    storage = StorageService(LocalStorage(projects_dir))
    storage.create_project_workspace("rev-proj")
    reg = SchemaRegistry(Settings().resolved_schemas_dir)
    schema = reg.load_schema("qa-pairs")

    gen = ReviewPackageGenerator()
    manifest = gen.generate(
        storage=storage,
        project_slug="rev-proj",
        workflow_id="wf-rev",
        dataset_name="RevDS",
        schema=schema,
        records=_sample_records(),
        dataset_card_markdown="# RevDS\n",
        export_manifest_payload={"commercial_ready": False},
        workflow_metadata={"workflow_id": "wf-rev", "openrouter_api_key": "should-be-stripped"},
    )
    zip_path = projects_dir / "rev-proj" / manifest.package_path
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        assert "dataset.jsonl" in names
        assert "schema.json" in names
        assert "package_manifest.json" in names
        assert "REVIEW_INSTRUCTIONS.md" in names
        wf_meta = json.loads(zf.read("workflow_metadata.json"))
        assert "openrouter_api_key" not in wf_meta
        assert not any(n.endswith((".db", ".sqlite", ".env")) for n in names)

    # Traversal ZIP extraction blocked
    evil_zip = tmp_path / "evil.zip"
    with zipfile.ZipFile(evil_zip, "w") as zf:
        zf.writestr("../../evil.txt", b"pwned")
    with pytest.raises(ReviewPackageError):
        safe_extract_zip(evil_zip, tmp_path / "extract_dest")

    # Wrong checksum rejected
    bad_payload = {
        "workflow_id": "wf-rev",
        "dataset_name": "RevDS",
        "review_status": "approved",
        "findings": [],
        "severity": "info",
        "affected_record_ids": [],
        "recommended_actions": [],
        "reviewer_type": "chatgpt_independent",
        "reviewed_at": "2026-12-02T12:00:00Z",
        "review_package_checksum": "0" * 64,
        "review_performed": True,
    }
    with pytest.raises(ReviewPackageError, match="checksum mismatch"):
        gen.validate_and_import_result(
            storage=storage,
            project_slug="rev-proj",
            workflow_id="wf-rev",
            payload=bad_payload,
        )

    # review_performed=False rejected
    unperformed = dict(bad_payload)
    unperformed["review_package_checksum"] = manifest.package_sha256
    unperformed["review_performed"] = False
    with pytest.raises(ReviewPackageError, match="review_performed=true"):
        gen.validate_and_import_result(
            storage=storage,
            project_slug="rev-proj",
            workflow_id="wf-rev",
            payload=unperformed,
        )

    # Valid import succeeds and preserves history
    good_payload = dict(bad_payload)
    good_payload["review_package_checksum"] = manifest.package_sha256
    imported = gen.validate_and_import_result(
        storage=storage,
        project_slug="rev-proj",
        workflow_id="wf-rev",
        payload=good_payload,
    )
    assert imported.review_status == "approved"
    history = json.loads(
        storage.read_file("rev-proj", ReviewPackageGenerator.HISTORY_PATH).decode("utf-8")
    )
    assert len(history) == 1
    assert history[0]["commercial_ready"] is False


@pytest.mark.asyncio
async def test_end_to_end_pipeline_artifacts_and_apis(tmp_path: Path) -> None:
    """Full local E2E test: create project/spec, run workflow, verify files, DB rows, and APIs."""
    db_url = f"sqlite:///{tmp_path / 'e2e.db'}"
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = tmp_path / "e2e_ckpt.sqlite"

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
                            {
                                "name": "synthesizer",
                                "objective": "generate",
                                "expected_output": "qa",
                            }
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
            else:
                # Deterministic fixture: valid records, exact dup, normalized dup, multi-category
                content = json.dumps(
                    {
                        "records": [
                            {
                                "record_id": "qa-1",
                                "question": "What is ADB?",
                                "answer": "Autonomous Dataset Builder.",
                                "category": "architecture",
                                "origin": "synthetic",
                            },
                            {
                                "record_id": "qa-2",
                                "question": "What is ADB?",
                                "answer": "Autonomous Dataset Builder.",
                                "category": "architecture",
                                "origin": "synthetic",
                            },
                            {
                                "record_id": "qa-3",
                                "question": "What   is  ADB?",
                                "answer": "Autonomous Dataset Builder.",
                                "category": "architecture",
                                "origin": "synthetic",
                            },
                            {
                                "record_id": "qa-4",
                                "question": "What format is Parquet?",
                                "answer": "Columnar binary format.",
                                "category": "storage",
                                "origin": "sourced",
                                "source_id": "local-notes",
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
        return ModelRouter(
            settings=settings,
            providers={ollama.provider_name: ollama},
        )

    worker = WorkflowWorker(
        session_factory=session_factory,
        settings=settings,
        model_router_factory=_router_factory,
        checkpoint_db_path=ckpt_path,
    )
    app = create_app(worker=worker)

    def _override_db():
        with session_factory() as db:
            yield db

    storage_svc = StorageService(LocalStorage(projects_dir))
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage_service] = lambda: storage_svc
    app.dependency_overrides[get_workflow_worker] = lambda: worker

    def _override_wf_service():
        with session_factory() as db:
            yield WorkflowService(db=db, worker=worker)

    def _override_art_service():
        with session_factory() as db:
            yield ArtifactService(db=db, storage=storage_svc)

    app.dependency_overrides[get_workflow_service] = _override_wf_service
    app.dependency_overrides[get_artifact_service] = _override_art_service

    with TestClient(app) as client:
        proj_resp = client.post(
            "/api/v1/projects",
            json={"name": "E2E Phase3", "category": "qa"},
        )
        assert proj_resp.status_code == 201
        project = proj_resp.json()

        spec_resp = client.post(
            f"/api/v1/projects/{project['id']}/specifications",
            json={
                "dataset_name": "E2E QA Dataset",
                "dataset_type": "qa-pairs",
                "description": "End to end Phase 3 verification",
                "target_size": 4,
            },
        )
        assert spec_resp.status_code == 201
        spec = spec_resp.json()

        wf_resp = client.post(
            f"/api/v1/projects/{project['id']}/workflows",
            json={"specification_id": spec["id"]},
        )
        assert wf_resp.status_code == 202
        wf_id = wf_resp.json()["id"]

        # Wait for the background worker started by TestClient lifespan to finish
        import asyncio

        wf_detail: dict[str, object] = {}
        for _ in range(100):
            wf_detail = client.get(f"/api/v1/workflows/{wf_id}").json()
            if wf_detail["status"] not in ("pending", "running"):
                break
            await asyncio.sleep(0.05)
        assert wf_detail["status"] in ("completed", "completed_with_warnings"), wf_detail

        # Check API endpoints
        q_resp = client.get(f"/api/v1/workflows/{wf_id}/quality")
        assert q_resp.status_code == 200
        q_data = q_resp.json()
        assert q_data["validation_report"]["passed"] is True
        assert q_data["deduplication_report"]["metrics"]["rejected_duplicate_count"] == 2
        assert q_data["deduplication_report"]["metrics"]["accepted_record_count"] == 2

        b_resp = client.get(f"/api/v1/workflows/{wf_id}/benchmark")
        assert b_resp.status_code == 200
        assert b_resp.json()["benchmark_report"]["profile"]["total_records"] == 2

        e_resp = client.get(f"/api/v1/workflows/{wf_id}/exports")
        assert e_resp.status_code == 200
        e_data = e_resp.json()
        assert e_data["export_manifest"]["commercial_ready"] is False
        assert e_data["review_package_exists"] is True
        assert e_data["review_state"] == "review_pending"

        arts_resp = client.get(f"/api/v1/projects/{project['id']}/artifacts")
        assert arts_resp.status_code == 200
        arts = arts_resp.json()
        assert len(arts) >= 10
        assert all(not a["relative_path"].startswith("/") for a in arts)

        # Download JSONL artifact & verify SHA-256 header
        jsonl_art = next(
            a for a in arts if a["relative_path"] == "07_packaging/jsonl/dataset.jsonl"
        )
        dl_resp = client.get(f"/api/v1/artifacts/{jsonl_art['id']}/download")
        assert dl_resp.status_code == 200
        assert hashlib.sha256(dl_resp.content).hexdigest() == jsonl_art["sha256_checksum"]
        assert len(dl_resp.text.splitlines()) == 2

        # Forbidden .db download blocked with 403
        with session_factory() as db:
            bad_art = DatasetArtifact(
                project_id=uuid.UUID(project["id"]),
                workflow_run_id=uuid.UUID(wf_id),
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

        # Import ChatGPT review result (422 on bad checksum, 200 on valid)
        bad_rev = client.post(
            f"/api/v1/workflows/{wf_id}/review-result",
            json={
                "workflow_id": wf_id,
                "dataset_name": "E2E QA Dataset",
                "review_status": "approved",
                "findings": [],
                "severity": "info",
                "affected_record_ids": [],
                "recommended_actions": [],
                "reviewer_type": "chatgpt_independent",
                "reviewed_at": "2026-12-02T12:00:00Z",
                "review_package_checksum": "f" * 64,
                "review_performed": True,
            },
        )
        assert bad_rev.status_code == 422

        good_rev = client.post(
            f"/api/v1/workflows/{wf_id}/review-result",
            json={
                "workflow_id": wf_id,
                "dataset_name": "E2E QA Dataset",
                "review_status": "approved",
                "findings": [],
                "severity": "info",
                "affected_record_ids": [],
                "recommended_actions": [],
                "reviewer_type": "chatgpt_independent",
                "reviewed_at": "2026-12-02T12:00:00Z",
                "review_package_checksum": e_data["review_package_checksum"],
                "review_performed": True,
            },
        )
        assert good_rev.status_code == 200
        assert client.get(f"/api/v1/workflows/{wf_id}/exports").json()["review_state"] == (
            "review_approved"
        )

        # Verify actual Parquet file on disk
        pq_file = projects_dir / project["slug"] / "07_packaging/parquet/dataset.parquet"
        assert pq.read_table(str(pq_file)).num_rows == 2

        # Verify Review ZIP on disk
        zip_file = projects_dir / project["slug"] / "08_chatgpt_review/chatgpt_review_package.zip"
        with zipfile.ZipFile(io.BytesIO(zip_file.read_bytes()), "r") as zf:
            assert len(zf.read("dataset.jsonl").decode("utf-8").splitlines()) == 2
