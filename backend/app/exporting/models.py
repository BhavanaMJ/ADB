"""Typed data contracts for dataset export, manifests, and ChatGPT review packages."""

from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class ExportFormat(str, Enum):
    """Supported dataset export formats."""

    JSONL = "jsonl"
    PARQUET = "parquet"
    CSV = "csv"
    HUGGINGFACE = "huggingface"


class ExportedFileInfo(BaseModel):
    """Verified metadata for a single exported file."""

    relative_path: str
    format: str
    split: str = "full"
    record_count: int = Field(ge=0)
    file_size: int = Field(ge=0)
    sha256_checksum: str
    verified: bool = True


class ExportManifest(BaseModel):
    """Comprehensive export manifest stored under workflow-scoped 07_packaging/v{N}/."""

    project_id: str
    workflow_id: str
    dataset_name: str
    dataset_version: int = Field(default=1, ge=1)
    export_version: int = Field(default=1, ge=1)
    schema_id: str
    schema_version: str
    export_timestamp: str
    export_formats: list[str] = Field(default_factory=list)
    files: list[ExportedFileInfo] = Field(default_factory=list)
    record_counts: dict[str, int] = Field(default_factory=dict)
    split_counts: dict[str, int] = Field(default_factory=dict)
    encoding_metadata: dict[str, Any] = Field(default_factory=dict)
    validation_report_ref: str | None = None
    benchmark_report_ref: str | None = None
    dataset_card_ref: str
    provenance_summary: dict[str, Any] = Field(default_factory=dict)
    exporter_version: str = "3.0.0"
    commercial_ready: bool = False
    release_ready: bool = False


class ReviewPackageManifest(BaseModel):
    """Manifest of files inside chatgpt_review_package.zip."""

    workflow_id: str
    export_version: int = Field(default=1, ge=1)
    dataset_name: str
    created_at: str
    package_path: str
    package_sha256: str
    package_size_bytes: int = Field(ge=0)
    files: list[dict[str, Any]] = Field(default_factory=list)


class ChatGPTReviewFinding(BaseModel):
    """Single finding inside an imported ChatGPT review result."""

    severity: Literal["error", "warning", "info"]
    message: str
    affected_record_ids: list[str] = Field(default_factory=list)
    recommended_action: str = ""


class ChatGPTReviewResult(BaseModel):
    """Validated contract for an imported independent ChatGPT QA review result."""

    workflow_id: str = Field(min_length=1)
    export_version: int = Field(default=1, ge=1)
    dataset_name: str = Field(min_length=1)
    review_status: Literal["approved", "needs_revision", "blocked"]
    findings: list[ChatGPTReviewFinding] = Field(default_factory=list)
    severity: Literal["error", "warning", "info"] = "info"
    affected_record_ids: list[str] = Field(default_factory=list)
    recommended_actions: list[str] = Field(default_factory=list)
    reviewer_type: str = Field(min_length=1)
    reviewed_at: str = Field(min_length=1)
    review_package_path: str | None = None
    review_package_checksum: str = Field(min_length=64, max_length=64)
    review_performed: bool


class ImportedReviewEnvelope(BaseModel):
    """Audit envelope for an imported (not yet operator-accepted) external review."""

    review_result_id: str
    export_version: int = Field(default=1, ge=1)
    review_package_path: str
    imported_at: str
    verified_by_operator: bool = False
    accepted: bool = False
    review_state: Literal[
        "review_result_imported_unverified",
        "review_needs_revision",
        "review_blocked",
    ]
    commercial_ready: bool = False
    release_ready: bool = False
    result: ChatGPTReviewResult


class ReviewAcceptanceRequest(BaseModel):
    """Explicit operator confirmation accepting a previously imported review result."""

    export_version: int = Field(default=1, ge=1)
    review_result_id: str = Field(min_length=1)
    review_package_checksum: str = Field(min_length=64, max_length=64)
    operator_id: str = Field(min_length=1)
    confirm_operator_reviewed: bool


class ReviewAcceptanceRecord(BaseModel):
    """Auditable record of explicit operator acceptance of an imported review result."""

    acceptance_id: str
    export_version: int = Field(default=1, ge=1)
    review_result_id: str
    review_package_checksum: str
    operator_id: str
    accepted_at: str
    confirm_operator_reviewed: bool
    commercial_ready: bool = False
    release_ready: bool = False


class ExportResult(BaseModel):
    """Result summary returned by ExportService."""

    export_version: int = 1
    manifest_path: str
    dataset_card_path: str
    review_package_path: str | None = None
    review_package_checksum: str | None = None
    files: list[ExportedFileInfo] = Field(default_factory=list)
    commercial_ready: bool = False
    release_ready: bool = False
    manifest: ExportManifest
