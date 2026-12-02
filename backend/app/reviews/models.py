"""Pydantic v2 contracts for Phase 6 review cases, evidence, gates, and release governance."""

from typing import Any, Literal

from pydantic import BaseModel, Field

IntendedUse = Literal[
    "internal_evaluation",
    "non_commercial_research",
    "commercial_use",
    "redistribution",
]

GateStatus = Literal["passed", "blocked", "needs_review", "not_applicable"]
QualityDecisionValue = Literal["approved", "changes_requested", "rejected", "not_applicable"]
RightsDecisionValue = Literal[
    "pending",
    "approved_with_conditions",
    "restricted",
    "rejected",
    "uncertain",
]
ChatGPTFindingDisposition = Literal["accepted", "rejected", "changes_requested"]


class ReviewCaseCreateRequest(BaseModel):
    """Create (or idempotently retrieve) a review case bound to an immutable export version."""

    project_id: str = Field(min_length=1)
    workflow_run_id: str = Field(min_length=1)
    export_version: int = Field(ge=1)
    intended_use: IntendedUse = "internal_evaluation"
    operator_id: str = Field(min_length=1, max_length=128)
    assigned_reviewer: str | None = Field(default=None, max_length=128)
    force_new_cycle: bool = False


class QualityDecisionRequest(BaseModel):
    """Record a human quality review decision."""

    operator_id: str = Field(min_length=1, max_length=128)
    decision: QualityDecisionValue
    rationale: str = Field(default="", max_length=4000)
    evidence_references: list[str] = Field(default_factory=list)


class SingleRightsDecisionInput(BaseModel):
    """Per-source human rights decision for commercial use and redistribution."""

    acquired_source_item_id: str = Field(min_length=1)
    commercial_use_decision: RightsDecisionValue
    redistribution_decision: RightsDecisionValue
    attribution_requirements: str | None = Field(default=None, max_length=2000)
    rationale: str = Field(min_length=1, max_length=4000)
    evidence_references: list[str] = Field(default_factory=list)


class RightsDecisionsRequest(BaseModel):
    """Batch of per-source rights decisions for a review case."""

    operator_id: str = Field(min_length=1, max_length=128)
    decisions: list[SingleRightsDecisionInput] = Field(min_length=1)


class ChatGPTFindingDispositionRequest(BaseModel):
    """Human disposition for imported ChatGPT review findings."""

    operator_id: str = Field(min_length=1, max_length=128)
    finding_index: int = Field(ge=0)
    disposition: ChatGPTFindingDisposition
    rationale: str = Field(min_length=1, max_length=4000)


class ReleaseApprovalRequest(BaseModel):
    """Explicit human release approval request for a review case."""

    operator_id: str = Field(min_length=1, max_length=128)
    rationale: str = Field(min_length=1, max_length=4000)
    confirm_legal_disclaimer_acknowledged: bool = True


class ReleaseWithdrawRequest(BaseModel):
    """Record a withdrawal of an existing release record without deleting evidence."""

    operator_id: str = Field(min_length=1, max_length=128)
    reason: str = Field(min_length=1, max_length=4000)


class GateResultResponse(BaseModel):
    """Single deterministic release-gate evaluation result."""

    gate_name: str
    status: GateStatus
    reasons: list[str] = Field(default_factory=list)
    evidence_references: list[str] = Field(default_factory=list)
    export_version: int
    export_digest: str
    evaluated_at: str


class GateEvaluationResponse(BaseModel):
    """Complete server-side gate evaluation for a review case."""

    review_case_id: str
    project_id: str
    workflow_run_id: str
    export_version: int
    export_digest: str
    intended_use: IntendedUse
    release_eligible: bool
    blocking_reasons: list[str] = Field(default_factory=list)
    gates: list[GateResultResponse] = Field(default_factory=list)
    evaluated_at: str
    disclaimer: str = (
        "ADB release governance reflects internal process, evidence, and operator review only; "
        "it does not constitute legal certification or automatic external publication."
    )


class VerifiedEvidenceBundle(BaseModel):
    """Verified evidence collected from immutable export and provenance storage."""

    project_id: str
    project_slug: str
    workflow_run_id: str
    export_version: int
    export_digest: str
    manifest_path: str
    manifest_checksum: str
    dataset_checksum: str
    review_package_checksum: str | None = None
    integrity_verified: bool
    integrity_errors: list[str] = Field(default_factory=list)
    missing_mandatory_reports: list[str] = Field(default_factory=list)
    export_manifest: dict[str, Any] = Field(default_factory=dict)
    dataset_card_present: bool = False
    dataset_card_excerpt: str | None = None
    schema_summary: dict[str, Any] = Field(default_factory=dict)
    validation_report: dict[str, Any] | None = None
    deduplication_report: dict[str, Any] | None = None
    benchmark_report: dict[str, Any] | None = None
    split_report: dict[str, Any] | None = None
    provenance_summary: dict[str, Any] = Field(default_factory=dict)
    acquired_sources: list[dict[str, Any]] = Field(default_factory=list)
    export_referenced_source_item_ids: list[str] = Field(default_factory=list)
    export_scan_errors: list[str] = Field(default_factory=list)
    synthetic_only: bool = False
    synthetic_has_source_dependency: bool = False
    chatgpt_review_imported: dict[str, Any] | None = None
    chatgpt_review_acceptance: dict[str, Any] | None = None


class RightsReviewResponse(BaseModel):
    """Serialized per-source rights review entry."""

    id: str
    review_case_id: str
    acquired_source_item_id: str
    provider: str
    provider_item_id: str
    source_url: str | None = None
    recorded_creator: str | None = None
    reported_license: str | None = None
    license_evidence_status: str
    commercial_use_decision: str
    redistribution_decision: str
    attribution_requirements: str | None = None
    evidence_references: list[str] = Field(default_factory=list)
    operator_id: str | None = None
    rationale: str | None = None
    reviewed_at: str | None = None


class ReviewDecisionResponse(BaseModel):
    """Serialized append-only human decision."""

    id: str
    review_case_id: str
    decision_category: str
    decision: str
    operator_id: str
    rationale: str
    evidence_references: list[str] = Field(default_factory=list)
    export_version: int
    export_digest: str
    created_at: str


class ReviewCaseResponse(BaseModel):
    """Serialized review case summary with current gate blockers."""

    id: str
    project_id: str
    workflow_run_id: str
    export_version: int
    export_digest: str
    manifest_checksum: str
    dataset_checksum: str
    review_package_checksum: str | None = None
    intended_use: str
    review_status: str
    quality_review_status: str
    rights_review_status: str
    overall_approval_status: str
    assigned_reviewer: str | None = None
    review_summary: dict[str, Any] = Field(default_factory=dict)
    blockers: list[str] = Field(default_factory=list)
    decisions: list[ReviewDecisionResponse] = Field(default_factory=list)
    rights_reviews: list[RightsReviewResponse] = Field(default_factory=list)
    created_at: str
    updated_at: str
    completed_at: str | None = None


class ReleaseRecordResponse(BaseModel):
    """Serialized immutable release record with snapshot integrity status."""

    id: str
    project_id: str
    workflow_run_id: str
    review_case_id: str
    export_version: int
    export_digest: str
    intended_use: str
    release_decision: str
    quality_gate_result: str
    rights_gate_result: str
    provenance_gate_result: str
    gate_results: dict[str, Any] = Field(default_factory=dict)
    approval_evidence: dict[str, Any] = Field(default_factory=dict)
    operator_id: str
    rationale: str
    snapshot_path: str
    snapshot_sha256: str
    snapshot_integrity_verified: bool = True
    snapshot_integrity_error: str | None = None
    withdrawn_at: str | None = None
    withdrawn_by: str | None = None
    withdrawal_reason: str | None = None
    created_at: str
    disclaimer: str = (
        "ADB release approval records internal governance verification for the specified "
        "intended use; it does not provide legal certification or external publication."
    )


class AuditEventResponse(BaseModel):
    """Serialized append-only governance audit event."""

    id: str
    review_case_id: str | None = None
    release_record_id: str | None = None
    event_type: str
    actor_id: str
    previous_status: str | None = None
    new_status: str | None = None
    reason: str
    evidence_references: list[str] = Field(default_factory=list)
    request_id: str | None = None
    created_at: str

