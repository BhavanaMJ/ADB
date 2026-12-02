"""Data acquisition, SSRF-safe download, local import, and provenance subsystem."""

from app.acquisition.exceptions import (
    AcquisitionError,
    AcquisitionLimitError,
    DownloadIntegrityError,
    LocalImportError,
    ProviderError,
    ProviderRateLimitError,
    ProviderUnavailableError,
    SSRFProtectionError,
)
from app.acquisition.importer import LocalDatasetImporter, ParsedImportDataset
from app.acquisition.license import classify_license_evidence
from app.acquisition.models import (
    AcquisitionRunManifest,
    AcquisitionStatus,
    LicenseEvidenceStatus,
    LocalImportReport,
    ProvenanceRecord,
    ProviderDescriptor,
    SourceItem,
    SourceLicenseEvidence,
    SourceSearchRequest,
    SourceSearchResult,
)
from app.acquisition.providers.registry import ProviderRegistry, build_provider_registry
from app.acquisition.security import DownloadedPayload, SafeHttpDownloader, validate_download_url
from app.acquisition.service import AcquisitionService

__all__ = [
    "AcquisitionError",
    "AcquisitionLimitError",
    "AcquisitionRunManifest",
    "AcquisitionService",
    "AcquisitionStatus",
    "DownloadIntegrityError",
    "DownloadedPayload",
    "LicenseEvidenceStatus",
    "LocalDatasetImporter",
    "LocalImportError",
    "LocalImportReport",
    "ParsedImportDataset",
    "ProvenanceRecord",
    "ProviderDescriptor",
    "ProviderError",
    "ProviderRateLimitError",
    "ProviderRegistry",
    "ProviderUnavailableError",
    "SSRFProtectionError",
    "SafeHttpDownloader",
    "SourceItem",
    "SourceLicenseEvidence",
    "SourceSearchRequest",
    "SourceSearchResult",
    "build_provider_registry",
    "classify_license_evidence",
    "validate_download_url",
]

