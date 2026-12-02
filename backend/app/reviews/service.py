"""Transactional service for Phase 6 human review, rights verification, and release governance."""

import hashlib
import json
import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.logging import request_id_var
from app.database.models.auth import User
from app.database.models.project import Project
from app.database.models.review import (
    AuditEvent,
    ReleaseRecord,
    ReviewCase,
    ReviewDecision,
    RightsReview,
)
from app.database.repositories.review_repository import ReviewRepository
from app.reviews.evidence import EvidenceCollector
from app.reviews.exceptions import (
    EvidenceIntegrityError,
    GateBlockedError,
    GovernanceError,
    GovernanceStorageError,
    ReleaseConflictError,
    ReviewNotFoundError,
    ReviewValidationError,
)
from app.reviews.gates import ReleaseGateEngine
from app.reviews.models import (
    AuditEventResponse,
    ChatGPTFindingDispositionRequest,
    GateEvaluationResponse,
    QualityDecisionRequest,
    ReleaseApprovalRequest,
    ReleaseRecordResponse,
    ReleaseWithdrawRequest,
    ReviewCaseCreateRequest,
    ReviewCaseResponse,
    ReviewDecisionResponse,
    RightsDecisionsRequest,
    RightsReviewResponse,
    VerifiedEvidenceBundle,
)
from app.storage import LocalStorage, StorageService
from app.storage.exceptions import FileAlreadyExistsError, FileNotFoundStorageError
from app.storage.path_manager import workflow_artifact_prefix

logger = logging.getLogger(__name__)


class ReviewGovernanceService:
    """Authoritative server-side service for review cases, rights, gates, and releases."""

    GOVERNANCE_SCHEMA_VERSION = "6.0.0"

    def __init__(self, db: Session, storage: StorageService) -> None:
        self._db = db
        self._storage = storage
        self._repo = ReviewRepository(db)
        self._collector = EvidenceCollector(db, storage)
        self._gates = ReleaseGateEngine()

    def create_review_case(
        self, req: ReviewCaseCreateRequest, *, actor_user: User | None = None
    ) -> ReviewCaseResponse:
        """Create or idempotently return a review case bound to an immutable export version."""
        actor_id, actor_user_id = self._resolve_actor(actor_user, req.operator_id)
        project_id = self._parse_uuid(req.project_id, "project_id")
        workflow_id = self._parse_uuid(req.workflow_run_id, "workflow_run_id")

        evidence = self._collector.collect(
            project_id=project_id,
            workflow_run_id=workflow_id,
            export_version=req.export_version,
        )

        existing = self._repo.find_active_review_case(
            project_id=project_id,
            workflow_run_id=workflow_id,
            export_version=req.export_version,
            export_digest=evidence.export_digest,
            intended_use=req.intended_use,
        )
        if existing is not None and not req.force_new_cycle:
            return self._to_case_response(existing, evidence=evidence)

        if existing is not None and req.force_new_cycle:
            if existing.overall_approval_status == "approved":
                raise ReleaseConflictError(
                    "Cannot supersede an already approved review case; "
                    "export a new version or withdraw the release first."
                )
            prev_status = existing.review_status
            existing.review_status = "superseded"
            existing.overall_approval_status = "superseded"
            self._repo.add_audit_event(
                AuditEvent(
                    review_case_id=existing.id,
                    event_type="review_case_superseded",
                    actor_id=actor_id,
                    actor_user_id=actor_user_id,
                    previous_status=prev_status,
                    new_status="superseded",
                    reason="New review cycle explicitly requested.",
                    evidence_references=[evidence.manifest_path],
                    request_id=request_id_var.get(),
                )
            )

        initial_rights_status = "not_applicable" if evidence.synthetic_only else "pending"
        case = ReviewCase(
            project_id=project_id,
            workflow_run_id=workflow_id,
            export_version=req.export_version,
            export_digest=evidence.export_digest,
            manifest_checksum=evidence.manifest_checksum,
            dataset_checksum=evidence.dataset_checksum,
            review_package_checksum=evidence.review_package_checksum,
            intended_use=req.intended_use,
            review_status="blocked" if not evidence.integrity_verified else "pending",
            quality_review_status="pending",
            rights_review_status=initial_rights_status,
            overall_approval_status="pending",
            assigned_reviewer=req.assigned_reviewer.strip() if req.assigned_reviewer else None,
            review_summary={
                "synthetic_only": evidence.synthetic_only,
                "acquired_source_count": len(evidence.acquired_sources),
                "missing_mandatory_reports": evidence.missing_mandatory_reports,
            },
            evidence_snapshot=evidence.model_dump(mode="json"),
        )
        self._repo.add_review_case(case)

        for src in evidence.acquired_sources:
            self._repo.add_rights_review(
                RightsReview(
                    review_case_id=case.id,
                    acquired_source_item_id=uuid.UUID(str(src["acquired_source_item_id"])),
                    provider=str(src["provider"]),
                    provider_item_id=str(src["provider_item_id"]),
                    source_url=src.get("source_page_url") or src.get("original_media_url"),
                    recorded_creator=src.get("creator"),
                    reported_license=src.get("reported_license"),
                    license_evidence_status=str(src.get("license_evidence_status") or "unknown"),
                    commercial_use_decision="pending",
                    redistribution_decision="pending",
                    evidence_references=[
                        str(src.get("provenance_path") or src["acquired_source_item_id"])
                    ],
                )
            )

        self._repo.add_audit_event(
            AuditEvent(
                review_case_id=case.id,
                event_type="review_case_created",
                actor_id=actor_id,
                actor_user_id=actor_user_id,
                previous_status=None,
                new_status=case.review_status,
                reason=(
                    f"Created review case for export v{req.export_version} "
                    f"({req.intended_use})."
                ),
                evidence_references=[evidence.manifest_path],
                request_id=request_id_var.get(),
            )
        )
        self._db.commit()
        self._db.refresh(case)
        return self._to_case_response(case, evidence=evidence)

    def list_review_cases(
        self,
        *,
        project_id: uuid.UUID | None = None,
        workflow_run_id: uuid.UUID | None = None,
        review_status: str | None = None,
        allowed_project_ids: list[uuid.UUID] | None = None,
    ) -> list[ReviewCaseResponse]:
        cases = self._repo.list_review_cases(
            project_id=project_id,
            workflow_run_id=workflow_run_id,
            review_status=review_status,
        )
        if allowed_project_ids is not None:
            allowed_set = set(allowed_project_ids)
            cases = [c for c in cases if c.project_id in allowed_set]
        return [self._to_case_response(c) for c in cases]

    def get_review_case(self, review_id: uuid.UUID) -> ReviewCaseResponse:
        case = self._require_case(review_id)
        evidence = self._safe_collect(case)
        return self._to_case_response(case, evidence=evidence)

    def get_evidence(self, review_id: uuid.UUID) -> VerifiedEvidenceBundle:
        case = self._require_case(review_id)
        return self._collector.collect(
            project_id=case.project_id,
            workflow_run_id=case.workflow_run_id,
            export_version=case.export_version,
        )

    def evaluate_gates(self, review_id: uuid.UUID) -> GateEvaluationResponse:
        case = self._require_case(review_id)
        evidence = self._collector.collect(
            project_id=case.project_id,
            workflow_run_id=case.workflow_run_id,
            export_version=case.export_version,
        )
        decisions = self._repo.list_decisions(case.id)
        rights_reviews = self._repo.list_rights_reviews(case.id)
        return self._gates.evaluate(
            review_case=case,
            evidence=evidence,
            decisions=decisions,
            rights_reviews=rights_reviews,
        )

    def record_quality_decision(
        self,
        review_id: uuid.UUID,
        req: QualityDecisionRequest,
        *,
        actor_user: User | None = None,
    ) -> ReviewCaseResponse:
        actor_id, actor_user_id = self._resolve_actor(actor_user, req.operator_id)
        case = self._require_mutable_case(review_id)
        rationale = req.rationale.strip()
        if req.decision in {"changes_requested", "rejected"} and not rationale:
            raise ReviewValidationError(
                f"Rationale is required when quality decision is {req.decision!r}."
            )

        evidence = self._collector.collect(
            project_id=case.project_id,
            workflow_run_id=case.workflow_run_id,
            export_version=case.export_version,
        )
        decisions = self._repo.list_decisions(case.id)

        if req.decision == "approved":
            if not evidence.integrity_verified:
                raise EvidenceIntegrityError(
                    "Cannot approve quality while export evidence integrity is incomplete or "
                    f"invalid: {evidence.integrity_errors + evidence.missing_mandatory_reports}"
                )
            val = evidence.validation_report or {}
            if not val or val.get("valid") is False or int(val.get("blocking_errors") or 0) > 0:
                raise ReviewValidationError(
                    "Cannot approve quality when mandatory validation failed or is missing."
                )
            unresolved = self._gates._unresolved_critical_chatgpt_findings(evidence, decisions)
            if unresolved:
                raise ReviewValidationError(
                    "Cannot approve quality with unresolved critical ChatGPT findings."
                )

        prev_status = case.review_status
        self._repo.add_decision(
            ReviewDecision(
                review_case_id=case.id,
                decision_category="quality",
                decision=req.decision,
                operator_id=actor_id,
                actor_user_id=actor_user_id,
                rationale=rationale or f"Quality decision: {req.decision}",
                evidence_references=req.evidence_references or ["validation_report"],
                export_version=case.export_version,
                export_digest=case.export_digest,
            )
        )

        case.quality_review_status = req.decision
        if req.decision == "rejected":
            case.review_status = "rejected"
            case.overall_approval_status = "rejected"
            case.completed_at = datetime.now(timezone.utc)
        elif req.decision == "changes_requested":
            case.review_status = "changes_requested"
        elif case.review_status == "pending":
            case.review_status = "in_progress"

        self._repo.add_audit_event(
            AuditEvent(
                review_case_id=case.id,
                event_type="quality_decision_recorded",
                actor_id=actor_id,
                actor_user_id=actor_user_id,
                previous_status=prev_status,
                new_status=case.review_status,
                reason=rationale or f"Quality marked {req.decision}",
                evidence_references=req.evidence_references or ["validation_report"],
                request_id=request_id_var.get(),
            )
        )
        self._db.commit()
        self._db.refresh(case)
        return self._to_case_response(case, evidence=evidence)

    def record_rights_decisions(
        self,
        review_id: uuid.UUID,
        req: RightsDecisionsRequest,
        *,
        actor_user: User | None = None,
    ) -> ReviewCaseResponse:
        actor_id, actor_user_id = self._resolve_actor(actor_user, req.operator_id)
        case = self._require_mutable_case(review_id)
        evidence = self._collector.collect(
            project_id=case.project_id,
            workflow_run_id=case.workflow_run_id,
            export_version=case.export_version,
        )
        rights_rows = self._repo.list_rights_reviews(case.id)
        by_item_id = {str(r.acquired_source_item_id): r for r in rights_rows}

        now = datetime.now(timezone.utc)
        prev_status = case.review_status
        for item_dec in req.decisions:
            rr = by_item_id.get(item_dec.acquired_source_item_id)
            if rr is None:
                raise ReviewValidationError(
                    f"Acquired source item {item_dec.acquired_source_item_id!r} is not "
                    "represented in this export's review case."
                )
            rr.commercial_use_decision = item_dec.commercial_use_decision
            rr.redistribution_decision = item_dec.redistribution_decision
            if item_dec.attribution_requirements is not None:
                rr.attribution_requirements = item_dec.attribution_requirements.strip()
            rr.operator_id = actor_id
            rr.actor_user_id = actor_user_id
            rr.rationale = item_dec.rationale.strip()
            rr.reviewed_at = now
            if item_dec.evidence_references:
                rr.evidence_references = list(item_dec.evidence_references)

            self._repo.add_decision(
                ReviewDecision(
                    review_case_id=case.id,
                    decision_category="commercial_use",
                    decision=item_dec.commercial_use_decision,
                    operator_id=actor_id,
                    actor_user_id=actor_user_id,
                    rationale=f"[{rr.provider_item_id}] {item_dec.rationale.strip()}",
                    evidence_references=rr.evidence_references,
                    export_version=case.export_version,
                    export_digest=case.export_digest,
                )
            )
            self._repo.add_decision(
                ReviewDecision(
                    review_case_id=case.id,
                    decision_category="redistribution",
                    decision=item_dec.redistribution_decision,
                    operator_id=actor_id,
                    actor_user_id=actor_user_id,
                    rationale=f"[{rr.provider_item_id}] {item_dec.rationale.strip()}",
                    evidence_references=rr.evidence_references,
                    export_version=case.export_version,
                    export_digest=case.export_digest,
                )
            )

        # Derive summary rights_review_status across all sources in the export
        all_decisions = [
            d
            for r in rights_rows
            for d in (r.commercial_use_decision, r.redistribution_decision)
        ]
        if any(d == "rejected" for d in all_decisions):
            case.rights_review_status = "rejected"
        elif any(d == "uncertain" for d in all_decisions):
            case.rights_review_status = "uncertain"
        elif any(d == "pending" for d in all_decisions):
            case.rights_review_status = "pending"
        elif any(d == "restricted" for d in all_decisions):
            case.rights_review_status = "restricted"
        else:
            case.rights_review_status = "approved_with_conditions"

        if case.review_status == "pending":
            case.review_status = "in_progress"

        self._repo.add_audit_event(
            AuditEvent(
                review_case_id=case.id,
                event_type="rights_decisions_recorded",
                actor_id=actor_id,
                actor_user_id=actor_user_id,
                previous_status=prev_status,
                new_status=case.review_status,
                reason=f"Recorded rights decisions for {len(req.decisions)} source item(s).",
                evidence_references=[d.acquired_source_item_id for d in req.decisions],
                request_id=request_id_var.get(),
            )
        )
        self._db.commit()
        self._db.refresh(case)
        return self._to_case_response(case, evidence=evidence)

    def record_chatgpt_finding_disposition(
        self,
        review_id: uuid.UUID,
        req: ChatGPTFindingDispositionRequest,
        *,
        actor_user: User | None = None,
    ) -> ReviewCaseResponse:
        actor_id, actor_user_id = self._resolve_actor(actor_user, req.operator_id)
        case = self._require_mutable_case(review_id)
        evidence = self._collector.collect(
            project_id=case.project_id,
            workflow_run_id=case.workflow_run_id,
            export_version=case.export_version,
        )
        imported = evidence.chatgpt_review_imported
        if not imported or not isinstance(imported.get("result"), dict):
            raise ReviewValidationError(
                "No imported ChatGPT review result exists for this export version."
            )
        findings = list(imported["result"].get("findings") or [])
        if req.finding_index >= len(findings):
            raise ReviewValidationError(
                f"finding_index {req.finding_index} out of range (total={len(findings)})."
            )

        self._repo.add_decision(
            ReviewDecision(
                review_case_id=case.id,
                decision_category="chatgpt_finding",
                decision=req.disposition,
                operator_id=actor_id,
                actor_user_id=actor_user_id,
                rationale=req.rationale.strip(),
                evidence_references=[f"finding:{req.finding_index}"],
                export_version=case.export_version,
                export_digest=case.export_digest,
            )
        )
        self._repo.add_audit_event(
            AuditEvent(
                review_case_id=case.id,
                event_type="chatgpt_finding_disposition",
                actor_id=actor_id,
                actor_user_id=actor_user_id,
                previous_status=case.review_status,
                new_status=case.review_status,
                reason=f"Finding #{req.finding_index} marked {req.disposition}: {req.rationale}",
                evidence_references=[f"finding:{req.finding_index}"],
                request_id=request_id_var.get(),
            )
        )
        self._db.commit()
        self._db.refresh(case)
        return self._to_case_response(case, evidence=evidence)

    def approve_release(
        self,
        review_id: uuid.UUID,
        req: ReleaseApprovalRequest,
        *,
        actor_user: User | None = None,
    ) -> ReleaseRecordResponse:
        actor_id, actor_user_id = self._resolve_actor(actor_user, req.operator_id)
        case = self._require_case(review_id)
        if case.review_status == "superseded":
            raise ReleaseConflictError("Cannot approve release for a superseded review case.")
        if case.overall_approval_status == "rejected" or case.review_status == "rejected":
            raise GateBlockedError("Cannot approve release for a rejected review case.")

        evidence = self._collector.collect(
            project_id=case.project_id,
            workflow_run_id=case.workflow_run_id,
            export_version=case.export_version,
        )

        # Idempotent / conflict check against existing ReleaseRecord for exact export & intent
        existing_rel = self._repo.find_release_record(
            project_id=case.project_id,
            workflow_run_id=case.workflow_run_id,
            export_version=case.export_version,
            export_digest=evidence.export_digest,
            intended_use=case.intended_use,
        )
        if existing_rel is not None:
            if (
                existing_rel.release_decision == "approved"
                and existing_rel.operator_id == actor_id
                and existing_rel.rationale == req.rationale.strip()
                and existing_rel.review_case_id == case.id
            ):
                return self._to_release_response(existing_rel, project_slug=evidence.project_slug)
            raise ReleaseConflictError(
                f"Conflicting release record already exists for v{case.export_version} "
                f"({case.intended_use}, status={existing_rel.release_decision!r})."
            )

        decisions = self._repo.list_decisions(case.id)
        rights_reviews = self._repo.list_rights_reviews(case.id)
        evaluation = self._gates.evaluate(
            review_case=case,
            evidence=evidence,
            decisions=decisions,
            rights_reviews=rights_reviews,
            include_pending_release_approval=True,
        )
        if not evaluation.release_eligible:
            raise GateBlockedError(
                "Release blocked by governance gates: " + "; ".join(evaluation.blocking_reasons)
            )

        # Fail closed if configured storage backend cannot guarantee atomic immutable writes
        if not isinstance(self._storage._backend, LocalStorage):
            raise GovernanceStorageError(
                "Immutable release snapshots require a local POSIX atomic storage backend; "
                "current backend cannot guarantee atomic create-only snapshot writes."
            )

        now_iso = datetime.now(timezone.utc).isoformat()
        prefix = workflow_artifact_prefix(str(case.workflow_run_id))
        snapshot_rel = (
            f"{prefix}08_governance/releases/v{case.export_version}/"
            f"release_{case.intended_use}.json"
        )
        snapshot_payload = {
            "governance_schema_version": self.GOVERNANCE_SCHEMA_VERSION,
            "legal_certification": False,
            "marketplace_published": False,
            "disclaimer": evaluation.disclaimer,
            "project_id": str(case.project_id),
            "workflow_run_id": str(case.workflow_run_id),
            "review_case_id": str(case.id),
            "export_version": case.export_version,
            "export_digest": evidence.export_digest,
            "manifest_checksum": evidence.manifest_checksum,
            "dataset_checksum": evidence.dataset_checksum,
            "review_package_checksum": evidence.review_package_checksum,
            "intended_use": case.intended_use,
            "operator_id": actor_id,
            "actor_user_id": str(actor_user_id) if actor_user_id else None,
            "rationale": req.rationale.strip(),
            "approved_at": now_iso,
            "dataset_card_present": evidence.dataset_card_present,
            "validation_summary": evidence.validation_report,
            "benchmark_summary": evidence.benchmark_report,
            "provenance_summary": evidence.provenance_summary,
            "gates": [g.model_dump(mode="json") for g in evaluation.gates],
            "rights_decisions": [
                self._to_rights_response(r).model_dump(mode="json") for r in rights_reviews
            ],
            "human_decisions": [
                self._to_decision_response(d).model_dump(mode="json") for d in decisions
            ],
        }
        snapshot_bytes = (
            json.dumps(snapshot_payload, sort_keys=True, indent=2, ensure_ascii=False) + "\n"
        ).encode("utf-8")
        snapshot_sha = hashlib.sha256(snapshot_bytes).hexdigest()

        created_snapshot = False
        try:
            self._storage.save_file(
                evidence.project_slug, snapshot_rel, snapshot_bytes, overwrite=False
            )
            created_snapshot = True
        except FileAlreadyExistsError as exc:
            raise ReleaseConflictError(
                f"Immutable release snapshot already exists at {snapshot_rel!r}."
            ) from exc

        gate_by_name = {g.gate_name: g.status for g in evaluation.gates}
        release = ReleaseRecord(
            project_id=case.project_id,
            workflow_run_id=case.workflow_run_id,
            review_case_id=case.id,
            export_version=case.export_version,
            export_digest=evidence.export_digest,
            intended_use=case.intended_use,
            release_decision="approved",
            quality_gate_result=gate_by_name["quality"],
            rights_gate_result=(
                "blocked"
                if any(
                    gate_by_name[k] == "blocked"
                    for k in ("commercial_use", "redistribution", "attribution")
                )
                else "passed"
            ),
            provenance_gate_result=gate_by_name["provenance"],
            gate_results={g.gate_name: g.model_dump(mode="json") for g in evaluation.gates},
            approval_evidence={
                "manifest_checksum": evidence.manifest_checksum,
                "dataset_checksum": evidence.dataset_checksum,
                "review_package_checksum": evidence.review_package_checksum,
            },
            operator_id=actor_id,
            actor_user_id=actor_user_id,
            rationale=req.rationale.strip(),
            snapshot_path=snapshot_rel,
            snapshot_sha256=snapshot_sha,
        )

        try:
            self._repo.add_release_record(release)
            self._repo.add_decision(
                ReviewDecision(
                    review_case_id=case.id,
                    decision_category="release_approval",
                    decision="approved",
                    operator_id=actor_id,
                    actor_user_id=actor_user_id,
                    rationale=req.rationale.strip(),
                    evidence_references=[snapshot_rel],
                    export_version=case.export_version,
                    export_digest=evidence.export_digest,
                )
            )
            prev_status = case.review_status
            case.review_status = "approved"
            case.overall_approval_status = "approved"
            case.completed_at = datetime.now(timezone.utc)
            self._repo.add_audit_event(
                AuditEvent(
                    review_case_id=case.id,
                    release_record_id=release.id,
                    event_type="release_approved",
                    actor_id=actor_id,
                    actor_user_id=actor_user_id,
                    previous_status=prev_status,
                    new_status="approved",
                    reason=req.rationale.strip(),
                    evidence_references=[snapshot_rel, evidence.manifest_path],
                    request_id=request_id_var.get(),
                )
            )
            self._db.commit()
            self._db.refresh(release)
            return self._to_release_response(release, project_slug=evidence.project_slug)
        except IntegrityError as exc:
            self._db.rollback()
            if created_snapshot:
                self._cleanup_snapshot(evidence.project_slug, snapshot_rel)
            raise ReleaseConflictError(
                "Concurrent or duplicate release approval detected for this export version."
            ) from exc
        except Exception as exc:
            self._db.rollback()
            if created_snapshot:
                self._cleanup_snapshot(evidence.project_slug, snapshot_rel)
            raise GovernanceError(f"Release approval failed and was rolled back: {exc}") from exc

    def list_releases(
        self,
        *,
        project_id: uuid.UUID | None = None,
        workflow_run_id: uuid.UUID | None = None,
        allowed_project_ids: list[uuid.UUID] | None = None,
    ) -> list[ReleaseRecordResponse]:
        records = self._repo.list_release_records(
            project_id=project_id, workflow_run_id=workflow_run_id
        )
        if allowed_project_ids is not None:
            allowed_set = set(allowed_project_ids)
            records = [r for r in records if r.project_id in allowed_set]
        return [self._to_release_response(r) for r in records]

    def get_release(self, release_id: uuid.UUID) -> ReleaseRecordResponse:
        rec = self._repo.get_release_record(release_id)
        if rec is None:
            raise ReviewNotFoundError(f"ReleaseRecord {release_id} not found.")
        project = self._db.get(Project, rec.project_id)
        return self._to_release_response(rec, project_slug=project.slug if project else None)

    def withdraw_release(
        self,
        release_id: uuid.UUID,
        req: ReleaseWithdrawRequest,
        *,
        actor_user: User | None = None,
    ) -> ReleaseRecordResponse:
        actor_id, actor_user_id = self._resolve_actor(actor_user, req.operator_id)
        rec = self._repo.get_release_record(release_id)
        if rec is None:
            raise ReviewNotFoundError(f"ReleaseRecord {release_id} not found.")
        if rec.release_decision == "withdrawn":
            raise ReleaseConflictError(f"ReleaseRecord {release_id} is already withdrawn.")

        prev_decision = rec.release_decision
        rec.release_decision = "withdrawn"
        rec.withdrawn_at = datetime.now(timezone.utc)
        rec.withdrawn_by = actor_id
        rec.withdrawn_by_user_id = actor_user_id
        rec.withdrawal_reason = req.reason.strip()

        case = self._repo.get_review_case(rec.review_case_id)
        if case is not None:
            case.overall_approval_status = "withdrawn"

        self._repo.add_audit_event(
            AuditEvent(
                review_case_id=rec.review_case_id,
                release_record_id=rec.id,
                event_type="release_withdrawn",
                actor_id=actor_id,
                actor_user_id=actor_user_id,
                previous_status=prev_decision,
                new_status="withdrawn",
                reason=req.reason.strip(),
                evidence_references=[rec.snapshot_path],
                request_id=request_id_var.get(),
            )
        )
        self._db.commit()
        self._db.refresh(rec)
        project = self._db.get(Project, rec.project_id)
        return self._to_release_response(rec, project_slug=project.slug if project else None)

    def get_audit_history(self, review_id: uuid.UUID) -> list[AuditEventResponse]:
        case = self._require_case(review_id)
        events = self._repo.list_audit_events(case.id)
        return [
            AuditEventResponse(
                id=str(e.id),
                review_case_id=str(e.review_case_id) if e.review_case_id else None,
                release_record_id=str(e.release_record_id) if e.release_record_id else None,
                event_type=e.event_type,
                actor_id=e.actor_id,
                previous_status=e.previous_status,
                new_status=e.new_status,
                reason=e.reason,
                evidence_references=list(e.evidence_references or []),
                request_id=e.request_id,
                created_at=e.created_at.isoformat(),
            )
            for e in events
        ]

    def _cleanup_snapshot(self, project_slug: str, snapshot_rel: str) -> None:
        backend = getattr(self._storage, "_backend", None)
        if backend is None:
            return
        try:
            backend.delete_file(project_slug, snapshot_rel)
        except Exception as exc:  # noqa: BLE001
            logger.error("Failed to clean up snapshot %s/%s: %s", project_slug, snapshot_rel, exc)

    def _require_case(self, review_id: uuid.UUID) -> ReviewCase:
        case = self._repo.get_review_case(review_id)
        if case is None:
            raise ReviewNotFoundError(f"ReviewCase {review_id} not found.")
        return case

    def _require_mutable_case(self, review_id: uuid.UUID) -> ReviewCase:
        case = self._require_case(review_id)
        if case.review_status == "superseded":
            raise ReleaseConflictError("Cannot modify a superseded review case.")
        if case.overall_approval_status == "approved":
            raise ReleaseConflictError(
                "Cannot modify an already approved review case; "
                "create a new review cycle or export version."
            )
        return case

    def _safe_collect(self, case: ReviewCase) -> VerifiedEvidenceBundle | None:
        try:
            return self._collector.collect(
                project_id=case.project_id,
                workflow_run_id=case.workflow_run_id,
                export_version=case.export_version,
            )
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _resolve_actor(
        actor_user: User | None, raw_operator_id: str
    ) -> tuple[str, uuid.UUID | None]:
        if actor_user is not None:
            return actor_user.username, actor_user.id
        clean = raw_operator_id.strip()
        if not clean:
            raise ReviewValidationError(
                "operator_id is required when no authenticated user is set."
            )
        return clean, None

    @staticmethod
    def _parse_uuid(raw: str, field_name: str) -> uuid.UUID:
        try:
            return uuid.UUID(raw)
        except ValueError as exc:
            raise ReviewValidationError(f"Invalid UUID for {field_name}: {raw!r}") from exc

    def _to_case_response(
        self, case: ReviewCase, *, evidence: VerifiedEvidenceBundle | None = None
    ) -> ReviewCaseResponse:
        decisions = self._repo.list_decisions(case.id)
        rights = self._repo.list_rights_reviews(case.id)
        blockers: list[str] = []
        if evidence is not None:
            eval_res = self._gates.evaluate(
                review_case=case,
                evidence=evidence,
                decisions=decisions,
                rights_reviews=rights,
            )
            blockers = eval_res.blocking_reasons
        return ReviewCaseResponse(
            id=str(case.id),
            project_id=str(case.project_id),
            workflow_run_id=str(case.workflow_run_id),
            export_version=case.export_version,
            export_digest=case.export_digest,
            manifest_checksum=case.manifest_checksum,
            dataset_checksum=case.dataset_checksum,
            review_package_checksum=case.review_package_checksum,
            intended_use=case.intended_use,
            review_status=case.review_status,
            quality_review_status=case.quality_review_status,
            rights_review_status=case.rights_review_status,
            overall_approval_status=case.overall_approval_status,
            assigned_reviewer=case.assigned_reviewer,
            review_summary=dict(case.review_summary or {}),
            blockers=blockers,
            decisions=[self._to_decision_response(d) for d in decisions],
            rights_reviews=[self._to_rights_response(r) for r in rights],
            created_at=case.created_at.isoformat(),
            updated_at=case.updated_at.isoformat(),
            completed_at=case.completed_at.isoformat() if case.completed_at else None,
        )

    @staticmethod
    def _to_decision_response(d: ReviewDecision) -> ReviewDecisionResponse:
        return ReviewDecisionResponse(
            id=str(d.id),
            review_case_id=str(d.review_case_id),
            decision_category=d.decision_category,
            decision=d.decision,
            operator_id=d.operator_id,
            rationale=d.rationale,
            evidence_references=list(d.evidence_references or []),
            export_version=d.export_version,
            export_digest=d.export_digest,
            created_at=d.created_at.isoformat(),
        )

    @staticmethod
    def _to_rights_response(r: RightsReview) -> RightsReviewResponse:
        return RightsReviewResponse(
            id=str(r.id),
            review_case_id=str(r.review_case_id),
            acquired_source_item_id=str(r.acquired_source_item_id),
            provider=r.provider,
            provider_item_id=r.provider_item_id,
            source_url=r.source_url,
            recorded_creator=r.recorded_creator,
            reported_license=r.reported_license,
            license_evidence_status=r.license_evidence_status,
            commercial_use_decision=r.commercial_use_decision,
            redistribution_decision=r.redistribution_decision,
            attribution_requirements=r.attribution_requirements,
            evidence_references=list(r.evidence_references or []),
            operator_id=r.operator_id,
            rationale=r.rationale,
            reviewed_at=r.reviewed_at.isoformat() if r.reviewed_at else None,
        )

    def _to_release_response(
        self, rec: ReleaseRecord, *, project_slug: str | None = None
    ) -> ReleaseRecordResponse:
        verified = True
        err: str | None = None
        if project_slug:
            try:
                raw = self._storage.read_file(project_slug, rec.snapshot_path)
                actual_sha = hashlib.sha256(raw).hexdigest()
                if actual_sha != rec.snapshot_sha256:
                    verified = False
                    err = (
                        f"Snapshot SHA-256 mismatch: expected {rec.snapshot_sha256}, "
                        f"got {actual_sha}."
                    )
            except FileNotFoundStorageError:
                verified = False
                err = f"Release snapshot missing at {rec.snapshot_path!r}."

        return ReleaseRecordResponse(
            id=str(rec.id),
            project_id=str(rec.project_id),
            workflow_run_id=str(rec.workflow_run_id),
            review_case_id=str(rec.review_case_id),
            export_version=rec.export_version,
            export_digest=rec.export_digest,
            intended_use=rec.intended_use,
            release_decision=rec.release_decision,
            quality_gate_result=rec.quality_gate_result,
            rights_gate_result=rec.rights_gate_result,
            provenance_gate_result=rec.provenance_gate_result,
            gate_results=dict(rec.gate_results or {}),
            approval_evidence=dict(rec.approval_evidence or {}),
            operator_id=rec.operator_id,
            rationale=rec.rationale,
            snapshot_path=rec.snapshot_path,
            snapshot_sha256=rec.snapshot_sha256,
            snapshot_integrity_verified=verified,
            snapshot_integrity_error=err,
            withdrawn_at=rec.withdrawn_at.isoformat() if rec.withdrawn_at else None,
            withdrawn_by=rec.withdrawn_by,
            withdrawal_reason=rec.withdrawal_reason,
            created_at=rec.created_at.isoformat(),
        )
