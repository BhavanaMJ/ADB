"""Explicit exceptions for dataset validation and deduplication."""


class ValidationEngineError(Exception):
    """Raised when the validation engine encounters an unrecoverable configuration error."""


class DeduplicationError(Exception):
    """Raised when the deduplication pipeline fails."""

