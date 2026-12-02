"""Phase 6 tests: human review, rights verification, release gates, snapshots, and APIs."""

import concurrent.futures
import hashlib
import json
import uuid
from collections.abc import Generator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.acquisition.models import AcquisitionStatus, LicenseEvidenceStatus
from app.api.schemas import DatasetSpecCreateRequest, ProjectCreateRequest
from app.core.config import Settings
from app.database.base import Base
from app.database.models.acquisition import AcquiredSourceItem, AcquisitionRun
from app.database.models.review import AuditEvent
from app.database.models.workflow_run import WorkflowRun, WorkflowStatus
from app.database.session import create_db_engine, get_db
from app.exporting.export_service import ExportService
from app.exporting.models import ExportFormat
from app.main import create_app
from app.registries.schema_registry import SchemaRegistry
from app.reviews import (
    EvidenceIntegrityError,
    GateBlockedError,
    GovernanceStorageError,
    ReleaseConflictError,
    ReviewGovernanceService,
    ReviewNotFoundError,
    ReviewValidationError,
)
from app.reviews.models import (
    ChatGPTFindingDispositionRequest,
    QualityDecisionRequest,
    ReleaseApprovalRequest,
    ReleaseWithdrawRequest,
    ReviewCaseCreateRequest,
    RightsDecisionsRequest,
    SingleRightsDecisionInput,
)
from app.services.artifact_service import ArtifactService
from app.services.project_service import ProjectService
from app.storage import LocalStorage, StorageService, get_storage_service
from app.storage.s3_storage import S3Storage
from tests.auth_helpers import authenticate_client_as_admin


def _build_env(tmp_path: Path) -> tuple[Any, sessionmaker[Session], StorageService, Settings]:
    settings = Settings(adb_workspace_root=tmp_path, rate_limit_enabled=False)
    settings.resolved_projects_dir.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(f"sqlite:///{tmp_path / 'phase6.db'}")
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    storage = StorageService(LocalStorage(settings.resolved_projects_dir))
    return engine, sf, storage, settings


def _seed_exported_workflow(
    db: Session,
    storage: StorageService,
    *,
    project_name: str = "Gov Proj",
    validation_valid: bool = True,
    acquired_items: list[dict[str, Any]] | None = None,
    records: list[dict[str, Any]] | None = None,
    export_version: int = 1,
) -> tuple[uuid.UUID, str, uuid.UUID, list[uuid.UUID]]:
    proj_svc = ProjectService(db=db, storage=storage)
    proj = proj_svc.create_project(ProjectCreateRequest(name=project_name, category="qa"))
    spec = proj_svc.create_specification(
        proj.id,
        DatasetSpecCreateRequest(
            dataset_name="GovDataset",
            dataset_type="qa-pairs",
            description="Governance test dataset",
            target_size=1,
            schema_definition={
                "schema_id": "qa-pairs",
                "version": "v1",
                "fields": [
                    {"name": "record_id", "type": "string", "required": True},
                    {"name": "question", "type": "string", "required": True},
                    {"name": "answer", "type": "string", "required": True},
                    {"name": "category", "type": "string", "required": True},
                    {"name": "origin", "type": "string", "required": True},
                ],
            },
        ),
    )

    acq_ids: list[uuid.UUID] = []
    if acquired_items:
        acq_run = AcquisitionRun(
            project_id=proj.id,
            provider="openverse",
            search_query="solar",
            status="acquired",
            selected_count=len(acquired_items),
            acquired_count=len(acquired_items),
        )
        db.add(acq_run)
        db.flush()
        for idx, spec_item in enumerate(acquired_items, start=1):
            item_id = uuid.uuid4()
            prov_rel = f"01_research/acquisitions/{acq_run.id}/items/{item_id}.provenance.json"
            asset_rel = f"01_research/acquisitions/{acq_run.id}/items/{item_id}.png"
            asset_bytes = f"asset-{idx}".encode()
            sha = hashlib.sha256(asset_bytes).hexdigest()
            if not spec_item.get("skip_asset_file"):
                storage.save_file(proj.slug, asset_rel, asset_bytes, overwrite=True)
            if not spec_item.get("skip_prov_file"):
                prov_sha = "0" * 64 if spec_item.get("corrupt_prov_sha") else sha
                storage.save_file(
                    proj.slug,
                    prov_rel,
                    json.dumps(
                        {
                            "source_item_id": str(item_id),
                            "project_id": str(proj.id),
                            "acquisition_run_id": str(acq_run.id),
                            "provider": spec_item.get("provider", "openverse"),
                            "provider_item_id": spec_item.get("provider_item_id", f"src-{idx}"),
                            "relative_storage_path": asset_rel,
                            "sha256": prov_sha,
                        }
                    ),
                    overwrite=True,
                )
            db.add(
                AcquiredSourceItem(
                    id=item_id,
                    project_id=proj.id,
                    acquisition_run_id=acq_run.id,
                    provider=spec_item.get("provider", "openverse"),
                    provider_item_id=spec_item.get("provider_item_id", f"src-{idx}"),
                    title=spec_item.get("title", f"Source {idx}"),
                    creator=spec_item.get("creator"),
                    source_page_url=spec_item.get("source_page_url", "https://openverse.org/1"),
                    original_media_url="https://upload.wikimedia.org/1.png",
                    media_type="image",
                    mime_type="image/png",
                    acquisition_status=AcquisitionStatus.ACQUIRED.value,
                    license_evidence_status=spec_item.get(
                        "license_evidence_status", LicenseEvidenceStatus.REPORTED.value
                    ),
                    relative_storage_path=asset_rel,
                    provenance_path=None if spec_item.get("missing_prov_path") else prov_rel,
                    file_checksum=sha,
                    file_size_bytes=len(asset_bytes),
                    provenance_metadata={
                        "reported_license_id": spec_item.get("reported_license", "CC-BY-4.0")
                    },
                )
            )
            acq_ids.append(item_id)

    wf = WorkflowRun(
        project_id=proj.id,
        specification_id=spec.id,
        status=WorkflowStatus.COMPLETED,
        acquired_source_item_ids=[str(i) for i in acq_ids],
        output_summary={
            "validation_result": {
                "valid": validation_valid,
                "passed": validation_valid,
                "blocking_errors": 0 if validation_valid else 1,
                "total_records": 1,
                "valid_records": 1 if validation_valid else 0,
            },
            "benchmark_result": {"total_records": 1, "metrics": []},
        },
    )
    db.add(wf)
    db.commit()

    recs = records or [
        {
            "record_id": "rec-1",
            "question": "What is solar PV?",
            "answer": "Photovoltaic power.",
            "category": "energy",
            "origin": "synthetic",
        }
    ]
    wf_prefix = f"workflows/{wf.id}/"
    storage.save_file(
        proj.slug,
        f"{wf_prefix}04_quality/validation_report.json",
        json.dumps(wf.output_summary["validation_result"]),
        overwrite=True,
    )
    storage.save_file(
        proj.slug,
        f"{wf_prefix}04_quality/deduplication_report.json",
        json.dumps({"metrics": {"unique_record_count": 1}}),
        overwrite=True,
    )
    storage.save_file(
        proj.slug,
        f"{wf_prefix}05_benchmark/benchmark_report.json",
        json.dumps(wf.output_summary["benchmark_result"]),
        overwrite=True,
    )
    storage.save_file(
        proj.slug,
        f"{wf_prefix}06_audit/deduplication_audit.json",
        json.dumps({"records_audited": 1}),
        overwrite=True,
    )

    schema_def = SchemaRegistry(Path(__file__).resolve().parents[2] / "schemas").load_schema(
        "qa-pairs", "v1"
    )
    ExportService().export_dataset(
        storage=storage,
        project_id=str(proj.id),
        project_slug=proj.slug,
        workflow_id=str(wf.id),
        dataset_name="GovDataset",
        dataset_type="qa-pairs",
        dataset_version=1,
        description="Governance test dataset",
        records=recs,
        schema=schema_def,
        formats=[ExportFormat.JSONL],
        export_version=export_version,
        validation_summary=wf.output_summary["validation_result"],
        benchmark_summary=wf.output_summary["benchmark_result"],
        provenance_summary={"acquired_source_item_ids": [str(i) for i in acq_ids]},
    )
    return proj.id, proj.slug, wf.id, acq_ids


def test_review_case_creation_identity_and_integrity_rejections(tmp_path: Path) -> None:
    """Covers valid creation, missing versions, cross-project refs, corrupt manifests."""
    engine, sf, storage, _ = _build_env(tmp_path)
    with sf() as db:
        proj_id, slug, wf_id, _ = _seed_exported_workflow(db, storage)
        other_proj = ProjectService(db=db, storage=storage).create_project(
            ProjectCreateRequest(name="Other", category="qa")
        )
        svc = ReviewGovernanceService(db, storage)

        # 1. Valid creation & idempotency
        case1 = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(proj_id),
                workflow_run_id=str(wf_id),
                export_version=1,
                intended_use="internal_evaluation",
                operator_id="op-1",
            )
        )
        case2 = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(proj_id),
                workflow_run_id=str(wf_id),
                export_version=1,
                intended_use="internal_evaluation",
                operator_id="op-1",
            )
        )
        assert case1.id == case2.id

        # 2. Nonexistent export version
        with pytest.raises(ReviewNotFoundError):
            svc.create_review_case(
                ReviewCaseCreateRequest(
                    project_id=str(proj_id),
                    workflow_run_id=str(wf_id),
                    export_version=99,
                    operator_id="op-1",
                )
            )

        # 3. Cross-project reference rejected
        with pytest.raises(EvidenceIntegrityError, match="does not belong"):
            svc.create_review_case(
                ReviewCaseCreateRequest(
                    project_id=str(other_proj.id),
                    workflow_run_id=str(wf_id),
                    export_version=1,
                    operator_id="op-1",
                )
            )

        # 4. Tampered dataset file checksum blocks gates & release
        storage.save_file(
            slug,
            f"workflows/{wf_id}/07_packaging/v1/jsonl/dataset.jsonl",
            b'{"record_id":"tampered"}\n',
            overwrite=True,
        )
        gates = svc.evaluate_gates(uuid.UUID(case1.id))
        assert not gates.release_eligible
        ev_gate = next(g for g in gates.gates if g.gate_name == "evidence_integrity")
        assert ev_gate.status == "blocked"

        # 5. Corrupt manifest rejected
        storage.save_file(
            slug,
            f"workflows/{wf_id}/07_packaging/v1/export_manifest.json",
            b"{not-json",
            overwrite=True,
        )
        with pytest.raises(EvidenceIntegrityError, match="Corrupt export manifest"):
            svc.get_evidence(uuid.UUID(case1.id))

    engine.dispose()


def test_quality_review_rules_and_mandatory_validation_blocking(tmp_path: Path) -> None:
    """Covers quality approval, failed validation blocking, and required rationales."""
    engine, sf, storage, _ = _build_env(tmp_path)
    with sf() as db:
        proj_id, _, wf_bad, _ = _seed_exported_workflow(
            db, storage, project_name="BadVal", validation_valid=False
        )
        proj2_id, _, wf_ok, _ = _seed_exported_workflow(
            db, storage, project_name="OkVal", validation_valid=True
        )
        svc = ReviewGovernanceService(db, storage)

        bad_case = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(proj_id),
                workflow_run_id=str(wf_bad),
                export_version=1,
                operator_id="op-1",
            )
        )
        with pytest.raises(ReviewValidationError, match="mandatory validation failed"):
            svc.record_quality_decision(
                uuid.UUID(bad_case.id),
                QualityDecisionRequest(operator_id="op-1", decision="approved", rationale="ok"),
            )

        ok_case = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(proj2_id),
                workflow_run_id=str(wf_ok),
                export_version=1,
                operator_id="op-1",
            )
        )
        with pytest.raises(ReviewValidationError, match="Rationale is required"):
            svc.record_quality_decision(
                uuid.UUID(ok_case.id),
                QualityDecisionRequest(
                    operator_id="op-1", decision="changes_requested", rationale="  "
                ),
            )
        with pytest.raises(ReviewValidationError, match="Rationale is required"):
            svc.record_quality_decision(
                uuid.UUID(ok_case.id),
                QualityDecisionRequest(operator_id="op-1", decision="rejected", rationale=""),
            )

        approved = svc.record_quality_decision(
            uuid.UUID(ok_case.id),
            QualityDecisionRequest(
                operator_id="op-1", decision="approved", rationale="All checks verified"
            ),
        )
        assert approved.quality_review_status == "approved"

    engine.dispose()


def test_rights_and_provenance_gates_and_synthetic_dependency_rules(tmp_path: Path) -> None:
    """Covers unknown/conflicting licenses, independent gates, missing prov, synthetic deps."""
    engine, sf, storage, _ = _build_env(tmp_path)
    with sf() as db:
        # 1. Unknown + conflicting license items
        p1, _, wf1, acq1 = _seed_exported_workflow(
            db,
            storage,
            project_name="RightsProj",
            acquired_items=[
                {
                    "provider_item_id": "item-unk",
                    "license_evidence_status": LicenseEvidenceStatus.UNKNOWN.value,
                    "reported_license": None,
                    "creator": "Alice",
                },
                {
                    "provider_item_id": "item-conf",
                    "license_evidence_status": LicenseEvidenceStatus.CONFLICTING.value,
                    "reported_license": "CC-BY / All Rights Reserved",
                    "creator": "Bob",
                },
            ],
        )
        svc = ReviewGovernanceService(db, storage)
        c_comm = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(p1),
                workflow_run_id=str(wf1),
                export_version=1,
                intended_use="commercial_use",
                operator_id="op-1",
            )
        )
        svc.record_quality_decision(
            uuid.UUID(c_comm.id),
            QualityDecisionRequest(operator_id="op-1", decision="approved", rationale="quality ok"),
        )
        # Unknown/conflicting license blocks commercial release
        with pytest.raises(GateBlockedError):
            svc.approve_release(
                uuid.UUID(c_comm.id),
                ReleaseApprovalRequest(operator_id="op-1", rationale="try release"),
            )

        # Approve commercial on item-unk, reject redistribution -> gates stay independent
        svc.record_rights_decisions(
            uuid.UUID(c_comm.id),
            RightsDecisionsRequest(
                operator_id="op-1",
                decisions=[
                    SingleRightsDecisionInput(
                        acquired_source_item_id=str(acq1[0]),
                        commercial_use_decision="approved_with_conditions",
                        redistribution_decision="rejected",
                        attribution_requirements="Credit Alice",
                        rationale="Written permission for commercial internal model training only",
                    )
                ],
            ),
        )
        gates = svc.evaluate_gates(uuid.UUID(c_comm.id))
        comm_gate = next(g for g in gates.gates if g.gate_name == "commercial_use")
        redist_gate = next(g for g in gates.gates if g.gate_name == "redistribution")
        assert comm_gate.status == "blocked"  # item-conf still conflicting
        assert redist_gate.status == "blocked"

        # 2. Missing provenance blocks release
        p2, _, wf2, _ = _seed_exported_workflow(
            db,
            storage,
            project_name="MissingProv",
            acquired_items=[{"provider_item_id": "no-prov", "skip_prov_file": True}],
        )
        c_noprov = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(p2),
                workflow_run_id=str(wf2),
                export_version=1,
                intended_use="internal_evaluation",
                operator_id="op-1",
            )
        )
        g_noprov = svc.evaluate_gates(uuid.UUID(c_noprov.id))
        assert next(g for g in g_noprov.gates if g.gate_name == "provenance").status == "blocked"

        # 3. Synthetic-only dataset does not require acquired-source rights review
        p3, _, wf3, _ = _seed_exported_workflow(db, storage, project_name="SynOnly")
        c_syn = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(p3),
                workflow_run_id=str(wf3),
                export_version=1,
                intended_use="commercial_use",
                operator_id="op-1",
            )
        )
        assert c_syn.rights_review_status == "not_applicable"
        g_syn = svc.evaluate_gates(uuid.UUID(c_syn.id))
        comm_syn = next(g for g in g_syn.gates if g.gate_name == "commercial_use")
        assert comm_syn.status == "not_applicable"

        # 4. Synthetic record with upstream source dependency cannot bypass rights/provenance review
        p4, _, wf4, _ = _seed_exported_workflow(
            db,
            storage,
            project_name="SynDep",
            records=[
                {
                    "record_id": "rec-dep",
                    "question": "What is solar PV?",
                    "answer": "Photovoltaic power.",
                    "category": "energy",
                    "origin": "synthetic",
                    "source_item_id": "unverified-upstream-1",
                }
            ],
        )
        c_dep = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(p4),
                workflow_run_id=str(wf4),
                export_version=1,
                intended_use="commercial_use",
                operator_id="op-1",
            )
        )
        g_dep = svc.evaluate_gates(uuid.UUID(c_dep.id))
        assert next(g for g in g_dep.gates if g.gate_name == "provenance").status == "blocked"
        assert next(g for g in g_dep.gates if g.gate_name == "commercial_use").status == "blocked"

    engine.dispose()


def test_chatgpt_approved_json_does_not_auto_approve_and_dispositions_tracked(
    tmp_path: Path,
) -> None:
    """Imported ChatGPT APPROVED JSON never auto-approves; critical findings block."""
    engine, sf, storage, _ = _build_env(tmp_path)
    with sf() as db:
        proj_id, slug, wf_id, _ = _seed_exported_workflow(db, storage, project_name="ChatGPTGov")
        # Read generated review package checksum
        pkg_bytes = storage.read_file(
            slug, f"workflows/{wf_id}/07_packaging/v1/08_chatgpt_review/chatgpt_review_package.zip"
        )
        pkg_sha = hashlib.sha256(pkg_bytes).hexdigest()

        art_svc = ArtifactService(db, storage)
        art_svc.import_review_result(
            wf_id,
            {
                "workflow_id": str(wf_id),
                "export_version": 1,
                "dataset_name": "GovDataset",
                "review_status": "approved",
                "findings": [
                    {
                        "severity": "error",
                        "message": "Check potential citation gap",
                        "affected_record_ids": ["rec-1"],
                    }
                ],
                "severity": "error",
                "reviewer_type": "chatgpt",
                "reviewed_at": "2026-12-02T00:00:00Z",
                "review_package_checksum": pkg_sha,
                "review_performed": True,
            },
        )

        svc = ReviewGovernanceService(db, storage)
        case = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(proj_id),
                workflow_run_id=str(wf_id),
                export_version=1,
                operator_id="op-1",
            )
        )
        # Even though ChatGPT JSON says review_status="approved", human review is still pending
        assert case.review_status == "pending"
        assert case.overall_approval_status == "pending"

        # Unresolved critical finding blocks quality approval
        with pytest.raises(ReviewValidationError, match="unresolved critical ChatGPT findings"):
            svc.record_quality_decision(
                uuid.UUID(case.id),
                QualityDecisionRequest(operator_id="op-1", decision="approved", rationale="try"),
            )

        # Operator explicitly resolves finding -> recorded in audit trail
        svc.record_chatgpt_finding_disposition(
            uuid.UUID(case.id),
            ChatGPTFindingDispositionRequest(
                operator_id="op-1",
                finding_index=0,
                disposition="accepted",
                rationale="Verified citation is accurate",
            ),
        )
        approved = svc.record_quality_decision(
            uuid.UUID(case.id),
            QualityDecisionRequest(operator_id="op-1", decision="approved", rationale="now ok"),
        )
        assert approved.quality_review_status == "approved"

    engine.dispose()


def test_immutable_release_snapshot_idempotency_version_isolation_and_withdrawal(
    tmp_path: Path,
) -> None:
    """Covers release approval, idempotency, conflict, version isolation, withdrawal, S3."""
    engine, sf, storage, _ = _build_env(tmp_path)
    with sf() as db:
        proj_id, slug, wf_id, acq_ids = _seed_exported_workflow(
            db,
            storage,
            project_name="RelProj",
            acquired_items=[
                {
                    "provider_item_id": "cc-1",
                    "license_evidence_status": LicenseEvidenceStatus.REPORTED.value,
                    "reported_license": "CC-BY-4.0",
                    "creator": "Curator",
                }
            ],
        )
        svc = ReviewGovernanceService(db, storage)
        case = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(proj_id),
                workflow_run_id=str(wf_id),
                export_version=1,
                intended_use="commercial_use",
                operator_id="op-1",
            )
        )
        svc.record_quality_decision(
            uuid.UUID(case.id),
            QualityDecisionRequest(
                operator_id="op-1", decision="approved", rationale="Quality good"
            ),
        )
        svc.record_rights_decisions(
            uuid.UUID(case.id),
            RightsDecisionsRequest(
                operator_id="op-1",
                decisions=[
                    SingleRightsDecisionInput(
                        acquired_source_item_id=str(acq_ids[0]),
                        commercial_use_decision="approved_with_conditions",
                        redistribution_decision="approved_with_conditions",
                        attribution_requirements="CC-BY Curator",
                        rationale="CC-BY permits commercial use with attribution",
                    )
                ],
            ),
        )

        rel1 = svc.approve_release(
            uuid.UUID(case.id),
            ReleaseApprovalRequest(operator_id="op-1", rationale="Approve commercial v1"),
        )
        assert rel1.release_decision == "approved"
        assert rel1.snapshot_integrity_verified is True

        # Idempotent repeated approval
        rel2 = svc.approve_release(
            uuid.UUID(case.id),
            ReleaseApprovalRequest(operator_id="op-1", rationale="Approve commercial v1"),
        )
        assert rel2.id == rel1.id

        # Conflicting approval fails closed
        with pytest.raises(ReleaseConflictError):
            svc.approve_release(
                uuid.UUID(case.id),
                ReleaseApprovalRequest(operator_id="op-2", rationale="Different operator"),
            )

        # New export version v2 does NOT inherit v1 approval
        wf_obj = db.get(WorkflowRun, wf_id)
        assert wf_obj is not None
        schema_v2 = SchemaRegistry(Path(__file__).resolve().parents[2] / "schemas").load_schema(
            "qa-pairs", "v1"
        )
        ExportService().export_dataset(
            storage=storage,
            project_id=str(proj_id),
            project_slug=slug,
            workflow_id=str(wf_id),
            dataset_name="GovDataset",
            dataset_type="qa-pairs",
            dataset_version=2,
            description="Updated dataset v2",
            records=[
                {
                    "record_id": "rec-2",
                    "question": "What is wind energy?",
                    "answer": "Turbine electricity.",
                    "category": "energy",
                    "origin": "synthetic",
                }
            ],
            schema=schema_v2,
            formats=[ExportFormat.JSONL],
            export_version=2,
            validation_summary=wf_obj.output_summary["validation_result"],
            benchmark_summary=wf_obj.output_summary["benchmark_result"],
            provenance_summary={"acquired_source_item_ids": [str(i) for i in acq_ids]},
        )
        case_v2 = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(proj_id),
                workflow_run_id=str(wf_id),
                export_version=2,
                intended_use="commercial_use",
                operator_id="op-1",
            )
        )
        assert case_v2.review_status == "pending"
        assert case_v2.overall_approval_status == "pending"

        # S3 / non-POSIX storage fails closed for immutable governance snapshots
        s3_mock = StorageService.__new__(StorageService)
        s3_mock._backend = object.__new__(S3Storage)
        s3_svc = ReviewGovernanceService(db, s3_mock)
        # Re-use case_v2 after approving quality/rights on local storage
        svc.record_quality_decision(
            uuid.UUID(case_v2.id),
            QualityDecisionRequest(operator_id="op-1", decision="approved", rationale="v2 ok"),
        )
        svc.record_rights_decisions(
            uuid.UUID(case_v2.id),
            RightsDecisionsRequest(
                operator_id="op-1",
                decisions=[
                    SingleRightsDecisionInput(
                        acquired_source_item_id=str(acq_ids[0]),
                        commercial_use_decision="approved_with_conditions",
                        redistribution_decision="approved_with_conditions",
                        attribution_requirements="CC-BY Curator",
                        rationale="CC-BY",
                    )
                ],
            ),
        )
        s3_svc._collector = svc._collector
        with pytest.raises(GovernanceStorageError, match="POSIX atomic"):
            s3_svc.approve_release(
                uuid.UUID(case_v2.id),
                ReleaseApprovalRequest(operator_id="op-1", rationale="try s3"),
            )

        # Withdrawal creates audit event and preserves original snapshot
        withdrawn = svc.withdraw_release(
            uuid.UUID(rel1.id),
            ReleaseWithdrawRequest(operator_id="op-1", reason="Upstream takedown notice"),
        )
        assert withdrawn.release_decision == "withdrawn"
        assert storage.read_file(slug, rel1.snapshot_path)
        audit_events = svc.get_audit_history(uuid.UUID(case.id))
        assert any(e.event_type == "release_withdrawn" for e in audit_events)

    engine.dispose()


def test_concurrent_release_approval_and_db_rollback_safety(tmp_path: Path) -> None:
    """Concurrent release approvals cannot create duplicate records; DB rollback cleans snapshot."""
    engine, sf, storage, _ = _build_env(tmp_path)
    with sf() as db:
        proj_id, slug, wf_id, _ = _seed_exported_workflow(db, storage, project_name="ConcProj")
        svc = ReviewGovernanceService(db, storage)
        case = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(proj_id),
                workflow_run_id=str(wf_id),
                export_version=1,
                intended_use="internal_evaluation",
                operator_id="op-1",
            )
        )
        svc.record_quality_decision(
            uuid.UUID(case.id),
            QualityDecisionRequest(operator_id="op-1", decision="approved", rationale="ok"),
        )

        # 1. DB commit failure cleans up newly written snapshot
        orig_commit = db.commit
        db.commit = lambda: (_ for _ in ()).throw(RuntimeError("db failure"))  # type: ignore[method-assign]
        with pytest.raises(Exception, match="rolled back"):
            svc.approve_release(
                uuid.UUID(case.id),
                ReleaseApprovalRequest(operator_id="op-1", rationale="should rollback"),
            )
        db.commit = orig_commit  # type: ignore[method-assign]
        assert not storage._backend.file_exists(
            slug,
            f"workflows/{wf_id}/08_governance/releases/v1/release_internal_evaluation.json",
        )

    # 2. Concurrent approval requests
    def _approve(op: str) -> str:
        with sf() as thread_db:
            s = ReviewGovernanceService(thread_db, storage)
            try:
                res = s.approve_release(
                    uuid.UUID(case.id),
                    ReleaseApprovalRequest(operator_id=op, rationale="concurrent"),
                )
                return f"ok:{res.id}"
            except ReleaseConflictError:
                return "conflict"

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(_approve, ["op-a", "op-b"]))
    assert sum(1 for o in outcomes if o.startswith("ok:")) == 1
    assert sum(1 for o in outcomes if o == "conflict") == 1

    engine.dispose()


def test_phase6_api_routes_and_immutable_audit(tmp_path: Path) -> None:
    """End-to-end FastAPI TestClient test for review creation, gates, approval, and audit."""
    engine, sf, storage, _ = _build_env(tmp_path)
    app = create_app()

    def _override_db() -> Generator[Session, None, None]:
        with sf() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_storage_service] = lambda: storage

    with sf() as db:
        proj_id, _, wf_id, _ = _seed_exported_workflow(db, storage, project_name="ApiGov")

    with TestClient(app) as client:
        authenticate_client_as_admin(client, sf)
        # Create review case
        resp = client.post(
            "/api/v1/reviews",
            json={
                "project_id": str(proj_id),
                "workflow_run_id": str(wf_id),
                "export_version": 1,
                "intended_use": "internal_evaluation",
                "operator_id": "api-op",
            },
        )
        assert resp.status_code == 201
        review_id = resp.json()["id"]

        # Release blocked before quality decision
        blocked = client.post(
            f"/api/v1/reviews/{review_id}/release-approval",
            json={"operator_id": "api-op", "rationale": "premature"},
        )
        assert blocked.status_code == 409

        # Quality decision + release approval
        q_resp = client.post(
            f"/api/v1/reviews/{review_id}/quality-decision",
            json={"operator_id": "api-op", "decision": "approved", "rationale": "valid"},
        )
        assert q_resp.status_code == 200

        rel_resp = client.post(
            f"/api/v1/reviews/{review_id}/release-approval",
            json={"operator_id": "api-op", "rationale": "approved via API"},
        )
        assert rel_resp.status_code == 201
        rel_id = rel_resp.json()["id"]
        assert rel_resp.json()["snapshot_integrity_verified"] is True

        # Audit history cannot be modified/deleted via public API
        audit_get = client.get(f"/api/v1/reviews/{review_id}/audit")
        assert audit_get.status_code == 200
        assert len(audit_get.json()) >= 3
        audit_del = client.delete(f"/api/v1/reviews/{review_id}/audit")
        assert audit_del.status_code == 405

        # Release retrieval & withdrawal
        rel_get = client.get(f"/api/v1/releases/{rel_id}")
        assert rel_get.status_code == 200
        w_resp = client.post(
            f"/api/v1/releases/{rel_id}/withdraw",
            json={"operator_id": "api-op", "reason": "Manual recall"},
        )
        assert w_resp.status_code == 200
        assert w_resp.json()["release_decision"] == "withdrawn"

    with sf() as db:
        assert db.query(AuditEvent).count() >= 4

    engine.dispose()


def test_modified_and_missing_acquired_asset_blocked(tmp_path: Path) -> None:
    """Tests A & B: Modified or missing acquired asset fails verification and blocks release."""
    engine, sf, storage, _ = _build_env(tmp_path)
    with sf() as db:
        # Test A: Modified acquired asset bytes while DB checksum & provenance JSON stay original
        p1, slug1, wf1, acq1 = _seed_exported_workflow(
            db,
            storage,
            project_name="ModAsset",
            acquired_items=[{"provider_item_id": "mod-1", "creator": "Alice"}],
        )
        svc = ReviewGovernanceService(db, storage)
        case1 = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(p1),
                workflow_run_id=str(wf1),
                export_version=1,
                intended_use="internal_evaluation",
                operator_id="op-1",
            )
        )
        item1 = db.get(AcquiredSourceItem, acq1[0])
        assert item1 is not None and item1.relative_storage_path is not None
        storage.save_file(slug1, item1.relative_storage_path, b"tampered-asset", overwrite=True)

        ev1 = svc.get_evidence(uuid.UUID(case1.id))
        assert ev1.acquired_sources[0]["provenance_verified"] is False
        assert "SHA-256 mismatch" in str(ev1.acquired_sources[0]["provenance_error"])
        gates1 = svc.evaluate_gates(uuid.UUID(case1.id))
        assert not gates1.release_eligible
        ev_g1 = next(g for g in gates1.gates if g.gate_name == "evidence_integrity")
        assert ev_g1.status == "blocked"
        assert next(g for g in gates1.gates if g.gate_name == "provenance").status == "blocked"

        # Test B: Missing acquired asset file with valid DB checksum & provenance JSON
        p2, slug2, wf2, acq2 = _seed_exported_workflow(
            db,
            storage,
            project_name="MissAsset",
            acquired_items=[{"provider_item_id": "miss-1", "creator": "Bob"}],
        )
        case2 = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(p2),
                workflow_run_id=str(wf2),
                export_version=1,
                intended_use="internal_evaluation",
                operator_id="op-1",
            )
        )
        item2 = db.get(AcquiredSourceItem, acq2[0])
        assert item2 is not None and item2.relative_storage_path is not None
        storage._backend.delete_file(slug2, item2.relative_storage_path)

        ev2 = svc.get_evidence(uuid.UUID(case2.id))
        assert ev2.acquired_sources[0]["provenance_verified"] is False
        assert "Missing acquired asset" in str(ev2.acquired_sources[0]["provenance_error"])
        gates2 = svc.evaluate_gates(uuid.UUID(case2.id))
        assert not gates2.release_eligible
        assert next(g for g in gates2.gates if g.gate_name == "provenance").status == "blocked"

    engine.dispose()


def test_mixed_declared_and_undeclared_source_dependencies_blocked(tmp_path: Path) -> None:
    """Test C: Undeclared source dependency in JSONL is detected when acquired_sources != []."""
    engine, sf, storage, _ = _build_env(tmp_path)
    with sf() as db:
        p1, _, wf1, _ = _seed_exported_workflow(
            db,
            storage,
            project_name="MixedDeps",
            acquired_items=[{"provider_item_id": "declared-1", "creator": "Alice"}],
            records=[
                {
                    "record_id": "rec-ok",
                    "question": "What is solar PV?",
                    "answer": "Photovoltaic power.",
                    "category": "energy",
                    "origin": "sourced",
                    "source_item_id": "declared-1",
                },
                {
                    "record_id": "rec-sneaky",
                    "question": "What is wind?",
                    "answer": "Wind energy.",
                    "category": "energy",
                    "origin": "synthetic",
                    "source_url": "https://undeclared.example.com/secret.pdf",
                },
            ],
        )
        svc = ReviewGovernanceService(db, storage)
        case = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(p1),
                workflow_run_id=str(wf1),
                export_version=1,
                intended_use="internal_evaluation",
                operator_id="op-1",
            )
        )
        ev = svc.get_evidence(uuid.UUID(case.id))
        assert ev.synthetic_has_source_dependency is True
        assert any("undeclared.example.com" in e for e in ev.integrity_errors)
        gates = svc.evaluate_gates(uuid.UUID(case.id))
        assert not gates.release_eligible
        assert next(g for g in gates.gates if g.gate_name == "provenance").status == "blocked"
        ev_g = next(g for g in gates.gates if g.gate_name == "evidence_integrity")
        assert ev_g.status == "blocked"

    engine.dispose()


def test_rights_review_coverage_mismatch_blocks_and_valid_coverage_passes(tmp_path: Path) -> None:
    """Tests D & E: Missing RightsReview row blocks rights gates; complete coverage passes."""
    from app.database.models.review import RightsReview

    engine, sf, storage, _ = _build_env(tmp_path)
    with sf() as db:
        p1, _, wf1, acq1 = _seed_exported_workflow(
            db,
            storage,
            project_name="RightsCov",
            acquired_items=[
                {"provider_item_id": "src-1", "creator": "Alice"},
                {"provider_item_id": "src-2", "creator": "Bob"},
            ],
            records=[
                {
                    "record_id": "rec-1",
                    "question": "Q1?",
                    "answer": "A1.",
                    "category": "energy",
                    "origin": "sourced",
                    "source_item_id": "src-1",
                },
                {
                    "record_id": "rec-2",
                    "question": "Q2?",
                    "answer": "A2.",
                    "category": "energy",
                    "origin": "sourced",
                    "source_item_id": "src-2",
                },
            ],
        )
        svc = ReviewGovernanceService(db, storage)
        case = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(p1),
                workflow_run_id=str(wf1),
                export_version=1,
                intended_use="commercial_use",
                operator_id="op-1",
            )
        )
        svc.record_quality_decision(
            uuid.UUID(case.id),
            QualityDecisionRequest(operator_id="op-1", decision="approved", rationale="ok"),
        )
        svc.record_rights_decisions(
            uuid.UUID(case.id),
            RightsDecisionsRequest(
                operator_id="op-1",
                decisions=[
                    SingleRightsDecisionInput(
                        acquired_source_item_id=str(acq1[0]),
                        commercial_use_decision="approved_with_conditions",
                        redistribution_decision="approved_with_conditions",
                        rationale="CC-BY",
                    ),
                    SingleRightsDecisionInput(
                        acquired_source_item_id=str(acq1[1]),
                        commercial_use_decision="approved_with_conditions",
                        redistribution_decision="approved_with_conditions",
                        rationale="CC-BY",
                    ),
                ],
            ),
        )
        # Test E: Valid complete coverage passes all prerequisite gates
        gates_ok = svc.evaluate_gates(uuid.UUID(case.id))
        assert next(g for g in gates_ok.gates if g.gate_name == "commercial_use").status == "passed"
        assert next(g for g in gates_ok.gates if g.gate_name == "redistribution").status == "passed"

        # Test D: Remove one RightsReview row -> coverage mismatch blocks rights & release
        rr_to_del = (
            db.query(RightsReview)
            .filter(
                RightsReview.review_case_id == uuid.UUID(case.id),
                RightsReview.acquired_source_item_id == acq1[1],
            )
            .one()
        )
        db.delete(rr_to_del)
        db.commit()

        gates_miss = svc.evaluate_gates(uuid.UUID(case.id))
        comm_miss = next(g for g in gates_miss.gates if g.gate_name == "commercial_use")
        redist_miss = next(g for g in gates_miss.gates if g.gate_name == "redistribution")
        assert comm_miss.status == "blocked"
        assert redist_miss.status == "blocked"
        assert any("Missing rights review record" in r for r in comm_miss.reasons)
        with pytest.raises(GateBlockedError):
            svc.approve_release(
                uuid.UUID(case.id),
                ReleaseApprovalRequest(operator_id="op-1", rationale="should block"),
            )

    engine.dispose()


def test_provenance_missing_and_mismatched_identity_fields_block(tmp_path: Path) -> None:
    """Missing or mismatched provenance identity fields fail verification and block release."""
    engine, sf, storage, _ = _build_env(tmp_path)
    with sf() as db:
        p1, slug1, wf1, acq1 = _seed_exported_workflow(
            db,
            storage,
            project_name="ProvId",
            acquired_items=[{"provider_item_id": "id-1", "creator": "Alice"}],
        )
        svc = ReviewGovernanceService(db, storage)
        case = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(p1),
                workflow_run_id=str(wf1),
                export_version=1,
                intended_use="internal_evaluation",
                operator_id="op-1",
            )
        )
        item = db.get(AcquiredSourceItem, acq1[0])
        assert item is not None and item.provenance_path is not None
        orig_prov = json.loads(storage.read_file(slug1, item.provenance_path).decode("utf-8"))

        # 1. Missing required field (provider omitted)
        missing_prov = dict(orig_prov)
        missing_prov.pop("provider")
        storage.save_file(slug1, item.provenance_path, json.dumps(missing_prov), overwrite=True)
        ev_miss = svc.get_evidence(uuid.UUID(case.id))
        assert ev_miss.acquired_sources[0]["provenance_verified"] is False
        assert "missing required identity field 'provider'" in str(
            ev_miss.acquired_sources[0]["provenance_error"]
        )
        g_miss = svc.evaluate_gates(uuid.UUID(case.id))
        assert next(g for g in g_miss.gates if g.gate_name == "provenance").status == "blocked"

        # 2. Mismatched identity field (acquisition_run_id changed)
        mismatched_prov = dict(orig_prov)
        mismatched_prov["acquisition_run_id"] = str(uuid.uuid4())
        storage.save_file(
            slug1, item.provenance_path, json.dumps(mismatched_prov), overwrite=True
        )
        ev_bad = svc.get_evidence(uuid.UUID(case.id))
        assert ev_bad.acquired_sources[0]["provenance_verified"] is False
        assert "acquisition_run_id mismatch" in str(
            ev_bad.acquired_sources[0]["provenance_error"]
        )
        g_bad = svc.evaluate_gates(uuid.UUID(case.id))
        assert next(g for g in g_bad.gates if g.gate_name == "provenance").status == "blocked"

    engine.dispose()


def test_malformed_jsonl_blocks_and_continues_scanning_remaining_lines(tmp_path: Path) -> None:
    """Malformed JSONL line records an integrity error and still scans later records."""
    engine, sf, storage, _ = _build_env(tmp_path)
    with sf() as db:
        p1, slug1, wf1, _ = _seed_exported_workflow(db, storage, project_name="BadJsonl")
        svc = ReviewGovernanceService(db, storage)
        case = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(p1),
                workflow_run_id=str(wf1),
                export_version=1,
                intended_use="internal_evaluation",
                operator_id="op-1",
            )
        )
        jsonl_rel = f"workflows/{wf1}/07_packaging/v1/jsonl/dataset.jsonl"
        later_valid = json.dumps(
            {
                "record_id": "rec-later",
                "question": "Q?",
                "answer": "A.",
                "category": "energy",
                "origin": "synthetic",
                "source_url": "https://later-undeclared.example.com/item",
            }
        )
        storage.save_file(
            slug1, jsonl_rel, f"{{broken-json\n{later_valid}\n".encode(), overwrite=True
        )

        ev = svc.get_evidence(uuid.UUID(case.id))
        assert any("Malformed JSONL record" in e for e in ev.export_scan_errors)
        assert any("later-undeclared.example.com" in e for e in ev.integrity_errors)
        gates = svc.evaluate_gates(uuid.UUID(case.id))
        assert not gates.release_eligible
        assert next(g for g in gates.gates if g.gate_name == "provenance").status == "blocked"
        ev_g = next(g for g in gates.gates if g.gate_name == "evidence_integrity")
        assert ev_g.status == "blocked"

    engine.dispose()


def test_extra_unreferenced_rights_row_blocks_release(tmp_path: Path) -> None:
    """Export referencing 1 source while RightsReview has an extra unreferenced source blocks."""
    engine, sf, storage, _ = _build_env(tmp_path)
    with sf() as db:
        p1, _, wf1, acq1 = _seed_exported_workflow(
            db,
            storage,
            project_name="ExtraRights",
            acquired_items=[
                {"provider_item_id": "used-1", "creator": "Alice"},
                {"provider_item_id": "unused-2", "creator": "Bob"},
            ],
            records=[
                {
                    "record_id": "rec-1",
                    "question": "Q1?",
                    "answer": "A1.",
                    "category": "energy",
                    "origin": "sourced",
                    "source_item_id": "used-1",
                }
            ],
        )
        svc = ReviewGovernanceService(db, storage)
        case = svc.create_review_case(
            ReviewCaseCreateRequest(
                project_id=str(p1),
                workflow_run_id=str(wf1),
                export_version=1,
                intended_use="commercial_use",
                operator_id="op-1",
            )
        )
        svc.record_quality_decision(
            uuid.UUID(case.id),
            QualityDecisionRequest(operator_id="op-1", decision="approved", rationale="ok"),
        )
        svc.record_rights_decisions(
            uuid.UUID(case.id),
            RightsDecisionsRequest(
                operator_id="op-1",
                decisions=[
                    SingleRightsDecisionInput(
                        acquired_source_item_id=str(acq1[0]),
                        commercial_use_decision="approved_with_conditions",
                        redistribution_decision="approved_with_conditions",
                        rationale="CC-BY",
                    ),
                    SingleRightsDecisionInput(
                        acquired_source_item_id=str(acq1[1]),
                        commercial_use_decision="approved_with_conditions",
                        redistribution_decision="approved_with_conditions",
                        rationale="CC-BY",
                    ),
                ],
            ),
        )
        ev = svc.get_evidence(uuid.UUID(case.id))
        assert ev.export_referenced_source_item_ids == [str(acq1[0])]

        gates = svc.evaluate_gates(uuid.UUID(case.id))
        comm = next(g for g in gates.gates if g.gate_name == "commercial_use")
        assert comm.status == "blocked"
        assert any("Unrelated rights review record" in r for r in comm.reasons)

    engine.dispose()
