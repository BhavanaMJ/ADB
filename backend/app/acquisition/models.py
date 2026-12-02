"""Typed Pydantic v2 contracts for data acquisition, provenance, and local import."""

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class AcquisitionStatus(str, Enum):
    """Explicit lifecycle statuses for source discovery and acquisition."""

    DISCOVERED = "discovered"
    SELECTED = "selected"
    ACQUIRING = "acquiring"
    ACQUIRED = "acquired"
    FAILED = "failed"
    REJECTED = "rejected"
    NEEDS_REVIEW = "needs_review"


class LicenseEvidenceStatus(str, Enum):
    """Truthful provenance status for source-reported license evidence."""

    REPORTED = "reported"
    UNKNOWN = "unknown"
    CONFLICTING = "conflicting"
    NOT_APPLICABLE = "not_applicable"


class SourceLicenseEvidence(BaseModel):
    """Conservative, non-legal-advice license evidence attached to a source item."""

    reported_license_id: str | None = None
    reported_license_url: str | None = None
    attribution_text: str | None = None
    license_evidence_status: LicenseEvidenceStatus = LicenseEvidenceStatus.UNKNOWN
    classification_summary: str = "Unknown license; manual rights review required."
    rights_review_required: bool = True
    commercial_ready: bool = False
    release_ready: bool = False


class ProviderDescriptor(BaseModel):
    """Public metadata describing a registered source discovery provider."""

    provider_id: str
    display_name: str
    supported_media_types: list[str] = Field(default_factory=list)
    supports_license_filter: bool = False
    requires_credentials: bool = False
    allowed_download_hosts: list[str] = Field(default_factory=list)


class SourceSearchRequest(BaseModel):
    """Normalized search request passed to a source discovery provider."""

    provider: str = Field(min_length=1)
    query: str = Field(min_length=1, max_length=256)
    media_type: str | None = None
    license_filter: str | None = None
    page: int = Field(default=1, ge=1, le=100)
    page_size: int = Field(default=20, ge=1, le=100)


class SourceItem(BaseModel):
    """Normalized preview/discovery item returned by a source provider."""

    provider: str
    provider_item_id: str
    title: str
    creator: str | None = None
    description: str | None = None
    source_page_url: str | None = None
    original_media_url: str | None = None
    thumbnail_url: str | None = None
    media_type: str = "unknown"
    mime_type: str | None = None
    file_size_bytes: int | None = None
    license_evidence: SourceLicenseEvidence = Field(default_factory=SourceLicenseEvidence)
    source_metadata: dict[str, Any] = Field(default_factory=dict)


class SourceSearchResult(BaseModel):
    """Normalized search result page with optional persisted search_id."""

    search_id: str | None = None
    provider: str
    query: str
    page: int = 1
    page_size: int = 20
    total_results: int | None = None
    items: list[SourceItem] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    searched_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ProvenanceRecord(BaseModel):
    """Immutable provenance record persisted for every acquired or imported item."""

    source_item_id: str
    provider: str
    provider_item_id: str
    source_page_url: str | None = None
    original_media_url: str | None = None
    retrieved_at: datetime
    creator: str | None = None
    title: str
    description: str | None = None
    reported_license_id: str | None = None
    reported_license_url: str | None = None
    attribution_text: str | None = None
    source_metadata: dict[str, Any] = Field(default_factory=dict)
    media_type: str
    mime_type: str | None = None
    file_size_bytes: int = Field(ge=0)
    sha256: str
    project_id: str
    acquisition_run_id: str
    relative_storage_path: str
    license_evidence_status: LicenseEvidenceStatus
    classification_summary: str
    rights_review_required: bool = True
    commercial_ready: bool = False
    release_ready: bool = False
    origin: str = "sourced"


class AcquisitionRunManifest(BaseModel):
    """Machine-readable manifest written atomically for an acquisition run."""

    acquisition_run_id: str
    project_id: str
    provider: str
    status: str
    selected_count: int = Field(ge=0)
    acquired_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    rejected_count: int = Field(ge=0)
    started_at: datetime
    completed_at: datetime | None = None
    items: list[ProvenanceRecord] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    commercial_ready: bool = False
    release_ready: bool = False


class LocalImportReport(BaseModel):
    """Structured report returned for a local tabular dataset import."""

    acquisition_run_id: str
    source_item_id: str
    original_filename: str
    file_format: str
    sha256: str
    file_size_bytes: int = Field(ge=0)
    row_count: int = Field(ge=0)
    malformed_row_count: int = Field(ge=0)
    columns: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    relative_storage_path: str
    provenance_manifest_path: str
    license_evidence_status: LicenseEvidenceStatus = LicenseEvidenceStatus.UNKNOWN
    rights_review_required: bool = True
    commercial_ready: bool = False
    release_ready: bool = False

