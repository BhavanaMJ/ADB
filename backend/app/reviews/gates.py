"""Deterministic server-side release gate engine for Phase 6 governance."""

from datetime import datetime, timezone
from typing import Any

from app.database.models.review import ReviewCase, ReviewDecision, RightsReview
from app.reviews.models import (
    GateEvaluationResponse,
    GateResultResponse,
    GateStatus,
    IntendedUse,
    VerifiedEvidenceBundle,
)


class ReleaseGateEngine:
    """Evaluates the 7 release gates strictly from persisted evidence and human decisions."""

    def evaluate(
        self,
        *,
        review_case: ReviewCase,
        evidence: VerifiedEvidenceBundle,
        decisions: list[ReviewDecision],
        rights_reviews: list[RightsReview],
        include_pending_release_approval: bool = False,
    ) -> GateEvaluationResponse:
        """Compute deterministic gate statuses and overall eligibility for `intended_use`."""
        now_iso = datetime.now(timezone.utc).isoformat()
        intended_use: IntendedUse = review_case.intended_use  # type: ignore[assignment]

        gates: list[GateResultResponse] = [
            self._eval_evidence_integrity(review_case, evidence, now_iso),
            self._eval_quality(review_case, evidence, decisions, now_iso),
            self._eval_provenance(review_case, evidence, now_iso),
            self._eval_commercial_use(review_case, evidence, rights_reviews, intended_use, now_iso),
            self._eval_redistribution(review_case, evidence, rights_reviews, intended_use, now_iso),
            self._eval_attribution(review_case, evidence, rights_reviews, intended_use, now_iso),
            self._eval_human_approval(
                review_case, decisions, include_pending_release_approval, now_iso
            ),
        ]

        blocking_reasons: list[str] = []
        for gate in gates:
            if gate.status in {"blocked", "needs_review"}:
                blocking_reasons.extend(f"[{gate.gate_name}] {r}" for r in gate.reasons)

        release_eligible = len(blocking_reasons) == 0

        return GateEvaluationResponse(
            review_case_id=str(review_case.id),
            project_id=str(review_case.project_id),
            workflow_run_id=str(review_case.workflow_run_id),
            export_version=review_case.export_version,
            export_digest=review_case.export_digest,
            intended_use=intended_use,
            release_eligible=release_eligible,
            blocking_reasons=blocking_reasons,
            gates=gates,
            evaluated_at=now_iso,
        )

    def _eval_evidence_integrity(
        self, case: ReviewCase, evidence: VerifiedEvidenceBundle, now_iso: str
    ) -> GateResultResponse:
        reasons: list[str] = []
        if case.export_digest != evidence.export_digest:
            reasons.append("Review case export_digest does not match current export manifest.")
        if case.manifest_checksum != evidence.manifest_checksum:
            reasons.append("Manifest checksum mismatch against review case binding.")
        if case.dataset_checksum != evidence.dataset_checksum:
            reasons.append("Dataset file checksums do not match review case binding.")
        reasons.extend(evidence.integrity_errors)
        for missing in evidence.missing_mandatory_reports:
            reasons.append(f"Mandatory report missing: {missing}")

        status: GateStatus = "blocked" if reasons else "passed"
        return GateResultResponse(
            gate_name="evidence_integrity",
            status=status,
            reasons=reasons or ["All export files, manifest, and mandatory reports verified."],
            evidence_references=[evidence.manifest_path],
            export_version=case.export_version,
            export_digest=case.export_digest,
            evaluated_at=now_iso,
        )

    def _eval_quality(
        self,
        case: ReviewCase,
        evidence: VerifiedEvidenceBundle,
        decisions: list[ReviewDecision],
        now_iso: str,
    ) -> GateResultResponse:
        reasons: list[str] = []
        val = evidence.validation_report or {}
        if not val:
            reasons.append("Mandatory validation report is missing.")
        else:
            if val.get("valid") is False:
                reasons.append("Mandatory schema/dataset validation failed (valid=false).")
            if int(val.get("blocking_errors") or 0) > 0:
                reasons.append(
                    f"Validation has {val.get('blocking_errors')} blocking error(s)."
                )
            if int(val.get("total_records") or 0) > 0 and int(val.get("valid_records") or 0) == 0:
                reasons.append("Dataset contains zero valid records.")

        # Unresolved critical ChatGPT findings block quality gate
        unresolved_critical = self._unresolved_critical_chatgpt_findings(evidence, decisions)
        if unresolved_critical:
            reasons.append(
                f"{len(unresolved_critical)} unresolved critical ChatGPT review finding(s) remain."
            )

        status: GateStatus
        if reasons:
            status = "blocked"
        elif case.quality_review_status in {"rejected", "changes_requested", "blocked"}:
            status = "blocked"
            reasons.append(f"Quality review status is {case.quality_review_status!r}.")
        elif case.quality_review_status == "pending":
            status = "needs_review"
            reasons.append("Human quality review decision is still pending.")
        elif case.quality_review_status == "approved":
            status = "passed"
            reasons.append("Human quality review approved with verified validation evidence.")
        else:
            status = "blocked"
            reasons.append(f"Quality review status {case.quality_review_status!r} does not pass.")

        return GateResultResponse(
            gate_name="quality",
            status=status,
            reasons=reasons,
            evidence_references=["validation_report", "benchmark_report"],
            export_version=case.export_version,
            export_digest=case.export_digest,
            evaluated_at=now_iso,
        )

    def _eval_provenance(
        self, case: ReviewCase, evidence: VerifiedEvidenceBundle, now_iso: str
    ) -> GateResultResponse:
        reasons: list[str] = []
        if evidence.export_scan_errors:
            reasons.extend(evidence.export_scan_errors)
        if evidence.synthetic_has_source_dependency:
            reasons.append(
                "Records declare upstream source dependencies without verified acquired provenance."
            )
        for src in evidence.acquired_sources:
            if not src.get("provenance_verified"):
                reasons.append(
                    f"Source {src.get('provider_item_id')}: "
                    f"{src.get('provenance_error') or 'unverified provenance'}"
                )

        if reasons:
            status: GateStatus = "blocked"
        elif evidence.synthetic_only:
            status = "passed"
            reasons = ["Synthetic-only dataset with no upstream acquired source dependencies."]
        else:
            status = "passed"
            reasons = [
                f"Verified provenance for {len(evidence.acquired_sources)} acquired source item(s)."
            ]

        return GateResultResponse(
            gate_name="provenance",
            status=status,
            reasons=reasons,
            evidence_references=[
                str(s.get("provenance_path") or s.get("acquired_source_item_id"))
                for s in evidence.acquired_sources
            ],
            export_version=case.export_version,
            export_digest=case.export_digest,
            evaluated_at=now_iso,
        )

    def _eval_commercial_use(
        self,
        case: ReviewCase,
        evidence: VerifiedEvidenceBundle,
        rights_reviews: list[RightsReview],
        intended_use: IntendedUse,
        now_iso: str,
    ) -> GateResultResponse:
        if evidence.synthetic_only and not evidence.synthetic_has_source_dependency:
            return GateResultResponse(
                gate_name="commercial_use",
                status="not_applicable",
                reasons=["No acquired sources; acquired-source commercial rights not applicable."],
                export_version=case.export_version,
                export_digest=case.export_digest,
                evaluated_at=now_iso,
            )

        reasons: list[str] = []
        reasons.extend(self._check_rights_coverage(evidence, rights_reviews))
        needs_rev = False
        if not rights_reviews and not reasons:
            reasons.append("Acquired source dependencies present without rights review records.")
        for rr in rights_reviews:
            if rr.license_evidence_status == "conflicting":
                reasons.append(
                    f"Source {rr.provider_item_id} has conflicting license evidence."
                )
            elif rr.commercial_use_decision in {"rejected", "restricted", "uncertain"}:
                if intended_use == "commercial_use":
                    reasons.append(
                        f"Source {rr.provider_item_id} commercial_use_decision is "
                        f"{rr.commercial_use_decision!r}."
                    )
            elif rr.commercial_use_decision == "pending" and intended_use == "commercial_use":
                needs_rev = True
                reasons.append(
                    f"Source {rr.provider_item_id} commercial_use_decision is pending."
                )
            if (
                rr.license_evidence_status == "unknown"
                and rr.commercial_use_decision == "pending"
                and intended_use == "commercial_use"
            ):
                reasons.append(f"Source {rr.provider_item_id} has unknown license.")

        if reasons and not needs_rev:
            status: GateStatus = "blocked"
        elif needs_rev:
            status = "needs_review"
        elif intended_use != "commercial_use" and any(
            rr.commercial_use_decision != "approved_with_conditions" for rr in rights_reviews
        ):
            status = "not_applicable"
            reasons = [
                f"Commercial use not requested for intended_use={intended_use!r}; "
                "commercial release remains unauthorized."
            ]
        else:
            status = "passed"
            reasons = ["All acquired sources have explicit commercial-use operator assessment."]

        return GateResultResponse(
            gate_name="commercial_use",
            status=status,
            reasons=reasons,
            evidence_references=[str(rr.acquired_source_item_id) for rr in rights_reviews],
            export_version=case.export_version,
            export_digest=case.export_digest,
            evaluated_at=now_iso,
        )

    def _eval_redistribution(
        self,
        case: ReviewCase,
        evidence: VerifiedEvidenceBundle,
        rights_reviews: list[RightsReview],
        intended_use: IntendedUse,
        now_iso: str,
    ) -> GateResultResponse:
        if evidence.synthetic_only and not evidence.synthetic_has_source_dependency:
            return GateResultResponse(
                gate_name="redistribution",
                status="not_applicable",
                reasons=["No acquired sources; acquired-source redistribution not applicable."],
                export_version=case.export_version,
                export_digest=case.export_digest,
                evaluated_at=now_iso,
            )

        reasons: list[str] = []
        reasons.extend(self._check_rights_coverage(evidence, rights_reviews))
        needs_rev = False
        if not rights_reviews and not reasons:
            reasons.append("Acquired source dependencies present without rights review records.")
        for rr in rights_reviews:
            if rr.license_evidence_status == "conflicting":
                reasons.append(
                    f"Source {rr.provider_item_id} has conflicting license evidence."
                )
            elif rr.redistribution_decision in {"rejected", "restricted", "uncertain"}:
                if intended_use == "redistribution":
                    reasons.append(
                        f"Source {rr.provider_item_id} redistribution_decision is "
                        f"{rr.redistribution_decision!r}."
                    )
            elif rr.redistribution_decision == "pending" and intended_use == "redistribution":
                needs_rev = True
                reasons.append(
                    f"Source {rr.provider_item_id} redistribution_decision is pending."
                )

        if reasons and not needs_rev:
            status: GateStatus = "blocked"
        elif needs_rev:
            status = "needs_review"
        elif intended_use != "redistribution" and any(
            rr.redistribution_decision != "approved_with_conditions" for rr in rights_reviews
        ):
            status = "not_applicable"
            reasons = [
                f"Redistribution not requested for intended_use={intended_use!r}; "
                "redistribution remains unauthorized."
            ]
        else:
            status = "passed"
            reasons = ["All acquired sources have explicit redistribution operator assessment."]

        return GateResultResponse(
            gate_name="redistribution",
            status=status,
            reasons=reasons,
            evidence_references=[str(rr.acquired_source_item_id) for rr in rights_reviews],
            export_version=case.export_version,
            export_digest=case.export_digest,
            evaluated_at=now_iso,
        )

    def _eval_attribution(
        self,
        case: ReviewCase,
        evidence: VerifiedEvidenceBundle,
        rights_reviews: list[RightsReview],
        intended_use: IntendedUse,
        now_iso: str,
    ) -> GateResultResponse:
        if evidence.synthetic_only and not evidence.synthetic_has_source_dependency:
            return GateResultResponse(
                gate_name="attribution",
                status="not_applicable",
                reasons=["Synthetic-only dataset; acquired-source attribution not applicable."],
                export_version=case.export_version,
                export_digest=case.export_digest,
                evaluated_at=now_iso,
            )

        coverage_errors = self._check_rights_coverage(evidence, rights_reviews)
        if coverage_errors:
            return GateResultResponse(
                gate_name="attribution",
                status="blocked",
                reasons=coverage_errors,
                evidence_references=[str(rr.acquired_source_item_id) for rr in rights_reviews],
                export_version=case.export_version,
                export_digest=case.export_digest,
                evaluated_at=now_iso,
            )

        missing_attr: list[str] = []
        for rr in rights_reviews:
            has_creator = bool((rr.recorded_creator or "").strip())
            has_attr_req = bool((rr.attribution_requirements or "").strip())
            if not has_creator and not has_attr_req and intended_use != "internal_evaluation":
                missing_attr.append(rr.provider_item_id)

        if missing_attr:
            return GateResultResponse(
                gate_name="attribution",
                status="needs_review",
                reasons=[
                    f"Attribution/creator missing for source(s): {', '.join(missing_attr)}."
                ],
                evidence_references=[str(rr.acquired_source_item_id) for rr in rights_reviews],
                export_version=case.export_version,
                export_digest=case.export_digest,
                evaluated_at=now_iso,
            )

        return GateResultResponse(
            gate_name="attribution",
            status="passed",
            reasons=["Attribution metadata or requirements recorded for acquired sources."],
            evidence_references=[str(rr.acquired_source_item_id) for rr in rights_reviews],
            export_version=case.export_version,
            export_digest=case.export_digest,
            evaluated_at=now_iso,
        )

    def _eval_human_approval(
        self,
        case: ReviewCase,
        decisions: list[ReviewDecision],
        include_pending_release_approval: bool,
        now_iso: str,
    ) -> GateResultResponse:
        if case.overall_approval_status == "rejected" or case.review_status == "rejected":
            return GateResultResponse(
                gate_name="human_approval",
                status="blocked",
                reasons=["Review case has been explicitly rejected."],
                export_version=case.export_version,
                export_digest=case.export_digest,
                evaluated_at=now_iso,
            )

        has_release_dec = any(
            d.decision_category == "release_approval" and d.decision == "approved"
            for d in decisions
        )
        if include_pending_release_approval or (
            case.overall_approval_status == "approved" and has_release_dec
        ):
            return GateResultResponse(
                gate_name="human_approval",
                status="passed",
                reasons=["Explicit operator release approval recorded."],
                export_version=case.export_version,
                export_digest=case.export_digest,
                evaluated_at=now_iso,
            )

        return GateResultResponse(
            gate_name="human_approval",
            status="needs_review",
            reasons=["Explicit human release approval has not yet been recorded."],
            export_version=case.export_version,
            export_digest=case.export_digest,
            evaluated_at=now_iso,
        )

    @staticmethod
    def _check_rights_coverage(
        evidence: VerifiedEvidenceBundle, rights_reviews: list[RightsReview]
    ) -> list[str]:
        expected_ids = {str(sid) for sid in evidence.export_referenced_source_item_ids if sid}
        covered_ids = {str(rr.acquired_source_item_id) for rr in rights_reviews}
        errors: list[str] = []
        missing = sorted(expected_ids - covered_ids)
        extra = sorted(covered_ids - expected_ids)
        if missing:
            errors.append(
                f"Missing rights review record(s) for acquired source(s): {', '.join(missing)}."
            )
        if extra:
            errors.append(
                f"Unrelated rights review record(s) not represented in export: {', '.join(extra)}."
            )
        return errors

    @staticmethod
    def _unresolved_critical_chatgpt_findings(
        evidence: VerifiedEvidenceBundle, decisions: list[ReviewDecision]
    ) -> list[int]:
        imported = evidence.chatgpt_review_imported or {}
        raw_result = imported.get("result")
        result = raw_result if isinstance(raw_result, dict) else {}
        findings: list[Any] = list(result.get("findings") or [])
        dispositions: dict[int, str] = {}
        for d in decisions:
            if d.decision_category == "chatgpt_finding":
                for ref in d.evidence_references:
                    if ref.startswith("finding:"):
                        try:
                            idx = int(ref.split(":", 1)[1])
                            dispositions[idx] = d.decision
                        except ValueError:
                            pass
        unresolved: list[int] = []
        for idx, finding in enumerate(findings):
            if isinstance(finding, dict) and finding.get("severity") == "error":
                disp = dispositions.get(idx)
                if disp not in {"accepted", "rejected"}:
                    unresolved.append(idx)
        return unresolved
