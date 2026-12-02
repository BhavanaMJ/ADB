"""Typed exceptions for Phase 7 authentication, sessions, CSRF, and RBAC."""


class AuthError(Exception):
    """Base error for authentication and authorization."""


class AuthenticationFailedError(AuthError):
    """Raised on invalid credentials or inactive account."""


class SessionExpiredError(AuthError):
    """Raised when a session is missing, revoked, or expired."""


class CSRFValidationError(AuthError):
    """Raised when CSRF token or Origin validation fails."""


class AuthorizationDeniedError(AuthError):
    """Raised when an authenticated user lacks required role or project membership."""


class BootstrapError(AuthError):
    """Raised when first-administrator bootstrap is disabled, misconfigured, or already done."""


class UserConflictError(AuthError):
    """Raised when username or email already exists."""


class UserNotFoundError(AuthError):
    """Raised when a target user or membership does not exist."""

