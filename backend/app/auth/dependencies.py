"""FastAPI authentication, CSRF protection, and project-scoped RBAC dependencies."""

import uuid
from collections.abc import Callable

from fastapi import Depends, HTTPException, Request, status
from sqlalchemy.orm import Session

from app.auth.exceptions import SessionExpiredError
from app.auth.security import constant_time_equals, hash_token
from app.auth.service import AuthService
from app.core.config import Settings, get_settings
from app.database.models.acquisition import AcquiredSourceItem, AcquisitionRun
from app.database.models.auth import ProjectRole, SystemRole, User, UserSession
from app.database.models.dataset_artifact import DatasetArtifact
from app.database.models.review import ReleaseRecord, ReviewCase
from app.database.models.workflow_run import WorkflowRun
from app.database.session import get_db

ALL_PROJECT_ROLES = frozenset(
    {
        ProjectRole.PROJECT_OWNER.value,
        ProjectRole.CONTRIBUTOR.value,
        ProjectRole.REVIEWER.value,
        ProjectRole.VIEWER.value,
    }
)
CONTRIBUTE_ROLES = frozenset(
    {
        ProjectRole.PROJECT_OWNER.value,
        ProjectRole.CONTRIBUTOR.value,
    }
)
REVIEW_ROLES = frozenset(
    {
        ProjectRole.PROJECT_OWNER.value,
        ProjectRole.REVIEWER.value,
    }
)
OWNER_ROLES = frozenset({ProjectRole.PROJECT_OWNER.value})
REVIEW_OR_CONTRIBUTE_ROLES = frozenset(
    {
        ProjectRole.PROJECT_OWNER.value,
        ProjectRole.CONTRIBUTOR.value,
        ProjectRole.REVIEWER.value,
    }
)

_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def get_current_user_allow_password_reset(
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> User:
    """Authenticate the caller from the HttpOnly session cookie (allows pending reset)."""
    raw_token = request.cookies.get(settings.auth_cookie_name) or ""
    svc = AuthService(db, settings)
    try:
        user, session = svc.validate_session(raw_token)
    except SessionExpiredError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc
    request.state.auth_user = user
    request.state.auth_session = session
    return user


def get_current_user(
    current_user: User = Depends(get_current_user_allow_password_reset),
) -> User:
    """Authenticate caller and block normal routes until forced password reset completes."""
    if current_user.must_reset_password:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Password reset required before accessing this resource.",
        )
    return current_user


def _enforce_csrf(
    request: Request,
    current_user: User,
    settings: Settings,
) -> User:
    if request.method in _SAFE_METHODS:
        return current_user

    origin = request.headers.get("origin")
    if origin is not None and origin.strip():
        allowed = settings.cors_origin_list
        if "*" not in allowed and origin.strip() not in allowed:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Origin not allowed for state-changing request.",
            )

    session: UserSession | None = getattr(request.state, "auth_session", None)
    csrf_cookie = request.cookies.get(settings.auth_csrf_cookie_name) or ""
    csrf_header = request.headers.get("x-csrf-token") or ""
    if (
        session is None
        or not csrf_cookie
        or not csrf_header
        or not constant_time_equals(csrf_cookie, csrf_header)
        or not constant_time_equals(hash_token(csrf_header), session.csrf_token_hash)
    ):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="CSRF validation failed.",
        )
    return current_user


def require_csrf_allow_password_reset(
    request: Request,
    current_user: User = Depends(get_current_user_allow_password_reset),
    settings: Settings = Depends(get_settings),
) -> User:
    """Enforce Origin and CSRF token on mutations while allowing pending password reset."""
    return _enforce_csrf(request, current_user, settings)


def require_csrf(
    request: Request,
    current_user: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> User:
    """Enforce Origin allowlist and double-submit + session-bound CSRF token on mutations."""
    return _enforce_csrf(request, current_user, settings)


def require_authenticated_mutation(
    current_user: User = Depends(require_csrf),
) -> User:
    """Require authenticated user + CSRF on non-project state-changing endpoints."""
    return current_user


def require_admin(
    current_user: User = Depends(require_csrf),
) -> User:
    """Require system ADMIN role (+ CSRF on state-changing methods)."""
    if current_user.system_role != SystemRole.ADMIN.value:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator privileges required.",
        )
    return current_user


def _resolve_project_id_from_request(request: Request, db: Session) -> uuid.UUID | None:
    """Resolve the owning project_id from path parameters or nested resource IDs."""
    params = request.path_params
    if "project_id" in params:
        try:
            return uuid.UUID(str(params["project_id"]))
        except ValueError:
            return None

    lookup_map: list[tuple[str, type[object]]] = [
        ("workflow_run_id", WorkflowRun),
        ("artifact_id", DatasetArtifact),
        ("review_id", ReviewCase),
        ("release_id", ReleaseRecord),
        ("run_id", AcquisitionRun),
        ("item_id", AcquiredSourceItem),
    ]
    for param_name, model_cls in lookup_map:
        if param_name in params:
            try:
                obj_id = uuid.UUID(str(params[param_name]))
            except ValueError:
                return None
            obj = db.get(model_cls, obj_id)
            if obj is None:
                return None
            proj_id = getattr(obj, "project_id", None)
            return proj_id if isinstance(proj_id, uuid.UUID) else None
    return None


def require_project_role(
    allowed_roles: frozenset[str],
) -> Callable[..., User]:
    """Dependency factory enforcing project membership, role permissions, and CSRF."""

    def _dependency(
        request: Request,
        current_user: User = Depends(require_csrf),
        db: Session = Depends(get_db),
        settings: Settings = Depends(get_settings),
    ) -> User:
        if current_user.system_role == SystemRole.ADMIN.value:
            return current_user

        project_id = _resolve_project_id_from_request(request, db)
        if project_id is None:
            # Do not leak whether a nested resource UUID exists in another project.
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Access denied or resource not accessible.",
            )

        svc = AuthService(db, settings)
        role = svc.get_effective_project_role(current_user, project_id)
        if role is None or role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient project permissions for this operation.",
            )
        return current_user

    return _dependency

