"""Exceptions for the Phase 8 Dataset Intelligence subsystem."""


class IntelligenceError(Exception):
    """Base error for dataset intelligence operations."""


class UnsupportedModalityError(IntelligenceError):
    """Raised when analysis is requested for a non-text, non-tabular modality."""


class IntelligenceNotFoundError(IntelligenceError):
    """Raised when a requested specification, artifact, workflow, or report is missing."""


class IntelligenceExecutionError(IntelligenceError):
    """Raised when dataset loading or analysis cannot be safely completed."""

