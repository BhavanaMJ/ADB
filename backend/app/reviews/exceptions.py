"""Typed exceptions for Phase 6 human review and release governance."""


class GovernanceError(Exception):
    """Base error for Phase 6 review and release governance."""


class ReviewNotFoundError(GovernanceError):
    """Raised when a review case, release record, project, or workflow is not found."""


class ReviewValidationError(GovernanceError):
    """Raised on invalid review requests, missing rationale, or invalid state transitions."""


class EvidenceIntegrityError(GovernanceError):
    """Raised when export artifacts are missing, corrupt, mismatched, or belong elsewhere."""


class GateBlockedError(GovernanceError):
    """Raised when release approval is attempted while one or more required gates are blocked."""


class ReleaseConflictError(GovernanceError):
    """Raised on conflicting release snapshot or duplicate/stale release attempts."""


class GovernanceStorageError(GovernanceError):
    """Raised when the configured storage backend cannot guarantee immutable snapshot writes."""

