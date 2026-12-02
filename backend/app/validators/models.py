"""Typed data contracts for validation and deduplication."""

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class ValidationStatus(str, Enum):
    """Explicit dataset validation outcome states."""

    PASSED = "passed"
    PASSED_WITH_WARNINGS = "passed_with_warnings"
    FAILED = "failed"
    BLOCKED = "blocked"


class FindingSeverity(str, Enum):
    """Severity levels for validation findings."""

    ERROR = "error"
    WARNING = "warning"
    INFO = "info"


class ExtraFieldPolicy(str, Enum):
    """Configured handling for fields not declared in the dataset schema."""

    PRESERVE_INFO = "preserve_info"
    WARN = "warn"
    ERROR = "error"


class ValidationFinding(BaseModel):
    """Single structured validation finding."""

    rule_id: str
    severity: FindingSeverity
    record_id: str | None = None
    field: str | None = None
    message: str
    recommended_correction: str
    blocking: bool = False


class ValidationReport(BaseModel):
    """Complete deterministic validation report."""

    workflow_id: str
    project_id: str
    dataset_name: str
    schema_id: str
    schema_version: str
    validation_timestamp: str
    total_records: int = Field(ge=0)
    valid_records: int = Field(ge=0)
    invalid_records: int = Field(ge=0)
    warning_count: int = Field(ge=0)
    error_count: int = Field(ge=0)
    info_count: int = Field(ge=0)
    duplicate_record_ids: list[str] = Field(default_factory=list)
    passed: bool
    status: ValidationStatus
    rules_executed: list[str] = Field(default_factory=list)
    findings: list[ValidationFinding] = Field(default_factory=list)
    summary_by_severity: dict[str, int] = Field(default_factory=dict)
    provenance_summary: dict[str, Any] = Field(default_factory=dict)
    validation_engine_version: str = "3.0.0"


class DeduplicationConfig(BaseModel):
    """Configuration for deterministic deduplication."""

    enabled: bool = True
    normalize_text: bool = True
    case_sensitive: bool = True
    near_duplicate_enabled: bool = False
    near_duplicate_threshold: float = Field(default=0.85, ge=0.0, le=1.0)
    comparison_fields: list[str] = Field(default_factory=list)


class DuplicateGroup(BaseModel):
    """Group of duplicate records linked to a single canonical record."""

    group_id: str
    canonical_record_id: str
    duplicate_record_ids: list[str] = Field(default_factory=list)
    detection_method: Literal["exact_hash", "normalized_text", "near_duplicate"]
    matching_fields: list[str] = Field(default_factory=list)
    similarity_score: float | None = None
    action: Literal["quarantined_duplicate", "flagged_near_duplicate"]


class DeduplicationAuditEntry(BaseModel):
    """Audit record for every duplicate or near-duplicate decision."""

    record_id: str
    canonical_record_id: str
    detection_method: Literal["exact_hash", "normalized_text", "near_duplicate"]
    matching_fields: list[str] = Field(default_factory=list)
    similarity_score: float | None = None
    action: str
    reason: str


class DeduplicationMetrics(BaseModel):
    """Reconciled deduplication accounting metrics."""

    input_record_count: int = Field(ge=0)
    unique_record_count: int = Field(ge=0)
    exact_duplicate_count: int = Field(ge=0)
    normalized_duplicate_count: int = Field(ge=0)
    near_duplicate_candidate_count: int = Field(ge=0)
    rejected_duplicate_count: int = Field(ge=0)
    accepted_record_count: int = Field(ge=0)
    duplicate_percentage: float = Field(ge=0.0, le=100.0)
    detection_method_counts: dict[str, int] = Field(default_factory=dict)


class DeduplicationReport(BaseModel):
    """Complete deterministic deduplication report."""

    workflow_id: str
    project_id: str
    dataset_name: str
    generated_at: str
    config: DeduplicationConfig
    metrics: DeduplicationMetrics
    duplicate_groups: list[DuplicateGroup] = Field(default_factory=list)
    rejected_records: list[dict[str, Any]] = Field(default_factory=list)
    audit_entries: list[DeduplicationAuditEntry] = Field(default_factory=list)
    accepted_records: list[dict[str, Any]] = Field(default_factory=list)
    engine_version: str = "3.0.0"

