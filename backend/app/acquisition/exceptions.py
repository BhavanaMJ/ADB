"""Typed exceptions for the Phase 5 data acquisition and provenance subsystem."""


class AcquisitionError(Exception):
    """Base exception for data acquisition and provenance failures."""


class ProviderError(AcquisitionError):
    """Raised when a source discovery provider fails."""


class ProviderUnavailableError(ProviderError):
    """Raised when a source provider is unreachable or times out."""


class ProviderRateLimitError(ProviderError):
    """Raised when a source provider responds with rate limiting (HTTP 429)."""


class SSRFProtectionError(AcquisitionError):
    """Raised when a URL or redirect destination violates SSRF/TLS security rules."""


class DownloadIntegrityError(AcquisitionError):
    """Raised when a downloaded payload fails size, MIME, or checksum verification."""


class LocalImportError(AcquisitionError):
    """Raised when a local dataset import is invalid, oversized, or conflicts."""


class AcquisitionLimitError(AcquisitionError):
    """Raised when selection count or total acquisition size exceeds configured limits."""

