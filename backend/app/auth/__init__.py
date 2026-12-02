"""Phase 7 identity, authentication, session, and RBAC subsystem."""

from app.auth.exceptions import (
    AuthenticationFailedError,
    AuthError,
    AuthorizationDeniedError,
    BootstrapError,
    CSRFValidationError,
    SessionExpiredError,
    UserConflictError,
    UserNotFoundError,
)
from app.auth.service import AuthService

__all__ = [
    "AuthError",
    "AuthService",
    "AuthenticationFailedError",
    "AuthorizationDeniedError",
    "BootstrapError",
    "CSRFValidationError",
    "SessionExpiredError",
    "UserConflictError",
    "UserNotFoundError",
]
