"""Typed data contracts for dataset profiling, metrics, splits, and leakage detection."""

from typing import Any

from pydantic import BaseModel, Field


class FieldProfile(BaseModel):
    """Per-field statistical and type profile."""

    field_name: str
    missing_count: int = Field(ge=0)
    empty_count: int = Field(ge=0)
    type_distribution: dict[str, int] = Field(default_factory=dict)
    min_string_length: int | None = None
    max_string_length: int | None = None
    avg_string_length: float | None = None
    avg_word_count: float | None = None


class DatasetProfile(BaseModel):
    """Comprehensive deterministic profile of a dataset."""

    total_records: int = Field(ge=0)
    unique_records: int = Field(ge=0)
    duplicate_records: int = Field(ge=0)
    dataset_size_bytes: int = Field(ge=0)
    schema_validity_percentage: float = Field(ge=0.0, le=100.0)
    origin_distribution: dict[str, int] = Field(default_factory=dict)
    category_distribution: dict[str, int] = Field(default_factory=dict)
    label_distribution: dict[str, int] = Field(default_factory=dict)
    class_imbalance_ratio: float | None = None
    field_profiles: list[FieldProfile] = Field(default_factory=list)
    split_counts: dict[str, int] = Field(default_factory=dict)


class QualityMetric(BaseModel):
    """Transparent quality or dataset-type-specific metric with formula and support flag."""

    name: str
    value: float | None = None
    scale: str
    unit: str
    formula: str
    interpretation: str
    supported: bool = True
    status: str = "computed"
    missing_prerequisites: list[str] = Field(default_factory=list)


class SplitConfig(BaseModel):
    """Configuration for optional deterministic dataset splitting."""

    enabled: bool = False
    train_ratio: float = Field(default=0.8, gt=0.0, lt=1.0)
    validation_ratio: float = Field(default=0.1, ge=0.0, lt=1.0)
    test_ratio: float = Field(default=0.1, ge=0.0, lt=1.0)
    random_seed: int = Field(default=42, ge=0)
    stratify_by: str | None = None


class SplitResult(BaseModel):
    """Deterministic split assignment and stratification report."""

    enabled: bool
    random_seed: int
    stratification_requested: bool = False
    stratified_applied: bool = False
    split_counts: dict[str, int] = Field(default_factory=dict)
    limitations: list[str] = Field(default_factory=list)
    splits: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)


class LeakageFinding(BaseModel):
    """Cross-split leakage finding."""

    leakage_type: str
    severity: str
    splits_involved: list[str] = Field(default_factory=list)
    affected_record_ids: list[str] = Field(default_factory=list)
    count: int = Field(ge=0)
    description: str


class BenchmarkReport(BaseModel):
    """Complete deterministic benchmarking and profiling report."""

    workflow_id: str
    project_id: str
    dataset_name: str
    dataset_type: str
    schema_id: str
    schema_version: str
    executed_at: str
    engine_version: str = "3.0.0"
    profile: DatasetProfile
    quality_metrics: list[QualityMetric] = Field(default_factory=list)
    dataset_type_metrics: dict[str, Any] = Field(default_factory=dict)
    unsupported_metrics: list[QualityMetric] = Field(default_factory=list)
    split_config: SplitConfig
    split_summary: dict[str, Any] = Field(default_factory=dict)
    leakage_findings: list[LeakageFinding] = Field(default_factory=list)
    leakage_limitations: list[str] = Field(default_factory=list)

