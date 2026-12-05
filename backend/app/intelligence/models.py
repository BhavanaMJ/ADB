"""Typed Pydantic v2 contracts for Phase 8 Dataset Intelligence."""

from typing import Any, Literal

from pydantic import BaseModel, Field

ModalityScope = Literal["text", "tabular"]
DiagnosticSeverity = Literal["error", "warning", "info"]
MeasurementType = Literal["measured", "heuristic"]


class IntelligenceFinding(BaseModel):
    """Single structured finding from specification, text, tabular, or coverage analysis."""

    finding_id: str
    category: str
    severity: DiagnosticSeverity
    title: str
    description: str
    evidence: dict[str, Any] = Field(default_factory=dict)
    affected_count: int = Field(default=0, ge=0)
    recommended_action: str
    measurement_type: MeasurementType = "measured"


class SpecDiagnosticReport(BaseModel):
    """Pre-generation specification intelligence diagnostics."""

    specification_id: str
    dataset_name: str
    dataset_type: str
    modality: ModalityScope
    valid_for_generation: bool
    error_count: int = Field(ge=0)
    warning_count: int = Field(ge=0)
    info_count: int = Field(ge=0)
    findings: list[IntelligenceFinding] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    analyzed_at: str


class ScriptDiagnostics(BaseModel):
    """Deterministic Unicode script composition diagnostics (not language-ID or fluency)."""

    total_script_chars: int = Field(default=0, ge=0)
    kannada_char_count: int = Field(default=0, ge=0)
    latin_char_count: int = Field(default=0, ge=0)
    other_alpha_char_count: int = Field(default=0, ge=0)
    kannada_char_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    latin_char_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    records_with_kannada: int = Field(default=0, ge=0)
    records_with_latin: int = Field(default=0, ge=0)
    records_mixed_kannada_latin: int = Field(default=0, ge=0)
    records_without_kannada_or_latin: int = Field(default=0, ge=0)
    declared_languages: list[str] = Field(default_factory=list)
    checks_performed: list[str] = Field(default_factory=list)
    checks_not_performed: list[str] = Field(default_factory=list)


class TextIntelligenceSummary(BaseModel):
    """Text dataset intelligence metrics and anomaly statistics."""

    record_count: int = Field(ge=0)
    text_fields: list[str] = Field(default_factory=list)
    label_field: str | None = None
    exact_duplicate_count: int = Field(default=0, ge=0)
    normalized_duplicate_count: int = Field(default=0, ge=0)
    near_duplicate_count: int = Field(default=0, ge=0)
    semantic_similarity_checked: bool = False
    semantic_near_duplicate_count: int | None = None
    class_distribution: dict[str, int] = Field(default_factory=dict)
    imbalance_ratio: float | None = None
    vocabulary_size: int = Field(default=0, ge=0)
    type_token_ratio: float = Field(default=0.0, ge=0.0, le=1.0)
    repeated_template_count: int = Field(default=0, ge=0)
    length_anomalies_count: int = Field(default=0, ge=0)
    malformed_or_contradictory_count: int = Field(default=0, ge=0)
    edge_case_counts: dict[str, int] = Field(default_factory=dict)
    min_char_length: int | None = None
    max_char_length: int | None = None
    avg_char_length: float | None = None
    script_diagnostics: ScriptDiagnostics | None = None


class NumericColumnStats(BaseModel):
    """Summary statistics and IQR outlier counts for a numeric column."""

    column: str
    count: int = Field(ge=0)
    null_count: int = Field(ge=0)
    min_value: float | None = None
    max_value: float | None = None
    mean_value: float | None = None
    std_value: float | None = None
    q1: float | None = None
    q3: float | None = None
    iqr_outlier_count: int = Field(default=0, ge=0)
    range_violation_count: int = Field(default=0, ge=0)


class TabularIntelligenceSummary(BaseModel):
    """Tabular dataset intelligence metrics and anomaly statistics."""

    row_count: int = Field(ge=0)
    column_count: int = Field(ge=0)
    columns: list[str] = Field(default_factory=list)
    schema_mismatch_count: int = Field(default=0, ge=0)
    null_counts_by_column: dict[str, int] = Field(default_factory=dict)
    null_rates_by_column: dict[str, float] = Field(default_factory=dict)
    type_violation_counts: dict[str, int] = Field(default_factory=dict)
    duplicate_row_count: int = Field(default=0, ge=0)
    duplicate_key_count: int = Field(default=0, ge=0)
    key_column: str | None = None
    categorical_distributions: dict[str, dict[str, int]] = Field(default_factory=dict)
    numeric_stats: list[NumericColumnStats] = Field(default_factory=list)
    constant_columns: list[str] = Field(default_factory=list)
    low_information_columns: list[str] = Field(default_factory=list)
    high_correlation_pairs: list[dict[str, Any]] = Field(default_factory=list)
    cross_column_violation_count: int = Field(default=0, ge=0)
    leakage_indicator_count: int = Field(default=0, ge=0)


class CategoryCoverageItem(BaseModel):
    """Coverage comparison for a single expected or observed category/intent."""

    name: str
    expected_count: int | None = None
    expected_ratio: float | None = None
    observed_count: int = Field(ge=0)
    observed_ratio: float = Field(ge=0.0, le=1.0)
    status: Literal["missing", "underrepresented", "balanced", "overrepresented", "unexpected"]


class CoverageAnalysis(BaseModel):
    """Measured and heuristic coverage analysis against specification requirements."""

    target_size: int | None = None
    observed_size: int = Field(ge=0)
    size_completion_ratio: float | None = None
    expected_categories: list[str] = Field(default_factory=list)
    missing_categories: list[str] = Field(default_factory=list)
    underrepresented_categories: list[str] = Field(default_factory=list)
    overrepresented_categories: list[str] = Field(default_factory=list)
    missing_attributes: list[str] = Field(default_factory=list)
    category_breakdown: list[CategoryCoverageItem] = Field(default_factory=list)
    measured_coverage_ratio: float | None = None
    heuristic_edge_case_coverage: dict[str, int] = Field(default_factory=dict)


class RegenerationAttemptRecord(BaseModel):
    """Record of a single bounded targeted regeneration attempt."""

    attempt: int = Field(ge=1)
    target_categories: list[str] = Field(default_factory=list)
    generated_count: int = Field(default=0, ge=0)
    validated_accepted_count: int = Field(default=0, ge=0)
    rejected_count: int = Field(default=0, ge=0)
    status: Literal["succeeded", "partial", "failed"]
    error: str | None = None


class RegenerationOutcome(BaseModel):
    """Complete audit outcome of a targeted regeneration operation."""

    regeneration_id: str
    reason: str
    target_categories: list[str] = Field(default_factory=list)
    max_attempts: int = Field(ge=1, le=5)
    attempts_executed: int = Field(ge=0)
    existing_accepted_preserved: int = Field(ge=0)
    newly_accepted_count: int = Field(ge=0)
    total_rejected_count: int = Field(ge=0)
    resulting_record_count: int = Field(ge=0)
    output_artifact_id: str | None = None
    output_artifact_version: int | None = None
    status: Literal["succeeded", "partial", "failed"]
    attempts: list[RegenerationAttemptRecord] = Field(default_factory=list)
    executed_at: str


class DatasetIntelligenceReport(BaseModel):
    """Versioned, reproducible Dataset Intelligence report for text or tabular datasets."""

    report_id: str
    report_version: int = Field(ge=1)
    project_id: str
    specification_id: str
    workflow_run_id: str | None = None
    dataset_artifact_id: str | None = None
    modality: ModalityScope
    dataset_name: str
    dataset_type: str
    record_count: int = Field(ge=0)
    schema_summary: dict[str, Any] = Field(default_factory=dict)
    findings: list[IntelligenceFinding] = Field(default_factory=list)
    findings_by_severity: dict[str, int] = Field(default_factory=dict)
    duplicate_summary: dict[str, Any] = Field(default_factory=dict)
    coverage_analysis: CoverageAnalysis
    text_summary: TextIntelligenceSummary | None = None
    tabular_summary: TabularIntelligenceSummary | None = None
    regeneration_outcomes: list[RegenerationOutcome] = Field(default_factory=list)
    recommendations: list[str] = Field(default_factory=list)
    limitations: list[str] = Field(default_factory=list)
    checks_not_performed: list[str] = Field(default_factory=list)
    deterministic_fingerprint: str
    generated_at: str


class AnalyzeIntelligenceRequest(BaseModel):
    """Request to run dataset intelligence analysis and persist a versioned report."""

    specification_id: str
    workflow_run_id: str | None = None
    dataset_artifact_id: str | None = None
    records: list[dict[str, Any]] | None = None
    near_duplicate_enabled: bool = True
    near_duplicate_threshold: float = Field(default=0.80, ge=0.1, le=1.0)
    semantic_similarity_enabled: bool = False


class SpecDiagnosticsRequest(BaseModel):
    """Request to run pre-generation specification diagnostics."""

    specification_id: str


class TargetedRegenerationRequest(BaseModel):
    """Request to regenerate only deficient categories/records with bounded retries."""

    specification_id: str
    workflow_run_id: str | None = None
    dataset_artifact_id: str | None = None
    target_categories: list[str] = Field(default_factory=list)
    reason: str = Field(min_length=3, max_length=500)
    records_per_category: int = Field(default=2, ge=1, le=20)
    max_attempts: int = Field(default=2, ge=1, le=5)

