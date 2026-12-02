"""Explicit exceptions for dataset export and review package operations."""


class ExportEngineError(Exception):
    """Base exception for dataset export failures."""


class ExportConflictError(ExportEngineError):
    """Raised when an immutable export target already exists with different content."""


class ParquetUnavailableError(ExportEngineError):
    """Raised when Parquet export is requested but PyArrow is unavailable."""


class ReviewPackageError(ExportEngineError):
    """Raised when review package generation, extraction, or review-result import fails."""
