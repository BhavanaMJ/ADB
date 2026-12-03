"""FastAPI routes for local authentication, session lifecycle, users, and memberships."""

import uuid

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from sqlalchemy.orm import Session

from app.auth.dependencies import (
    ALL_PROJECT_ROLES,
    OWNER_ROLES,
    get_current_user_allow_password_reset,
    require_admin,
    require_csrf_allow_password_reset,
    require_project_role,
)
from app.auth.exceptions import (
    AuthenticationFailedError,
    AuthError,
    UserConflictError,
    UserNotFoundError,
)
from app.auth.models import (
    AuthSessionResponse,
    LoginRequest,
    PasswordChangeRequest,
    PasswordResetRequest,
    ProjectMembershipRequest,
    ProjectMembershipResponse,
    UserCreateRequest,
    UserResponse,
    UserStatusUpdateRequest,
)
from app.auth.service import AuthService
from app.core.config import Settings, get_settings
from app.core.rate_limit import build_rate_limiter, derive_client_key_hash
from app.database.models.auth import User, UserSession
from app.database.session import get_db

router = APIRouter(tags=["auth"])


def _handle_auth_error(exc: AuthError) -> HTTPException:
    if isinstance(exc, AuthenticationFailedError):
        return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc))
    if isinstance(exc, UserConflictError):
        return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))
    if isinstance(exc, UserNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    return HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))


@router.post(
    "/auth/login",
    response_model=AuthSessionResponse,
    summary="Authenticate with local username/email and password",
)
def login(
    payload: LoginRequest,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AuthSessionResponse:
    # Dedicated login rate limiting (even when global rate limiter is active)
    if settings.rate_limit_enabled:
        limiter = getattr(request.app.state, "login_rate_limiter", None)
        if limiter is None:
            limiter = build_rate_limiter(settings)
            request.app.state.login_rate_limiter = limiter
        peer_host = request.client.host if request.client else "unknown"
        client_key = derive_client_key_hash(
            client_host=peer_host,
            forwarded_for=request.headers.get("x-forwarded-for"),
            trusted_proxy_hosts=settings.trusted_proxy_hosts,
        )
        if limiter is not None:
            decision = limiter.check_and_consume(
                f"auth_login:{client_key}",
                limit=settings.auth_login_rate_limit_requests,
                window_seconds=settings.auth_login_rate_limit_window_seconds,
            )
            if not decision.allowed:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Too many login attempts; please try again later.",
                    headers={"Retry-After": str(decision.retry_after_seconds)},
                )

    svc = AuthService(db, settings)
    try:
        user, raw_session, raw_csrf, session = svc.authenticate(
            identifier=payload.identifier, password=payload.password
        )
    except AuthError as exc:
        raise _handle_auth_error(exc) from exc

    response.set_cookie(
        key=settings.auth_cookie_name,
        value=raw_session,
        max_age=settings.auth_session_ttl_seconds,
        httponly=True,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
        path="/",
    )
    response.set_cookie(
        key=settings.auth_csrf_cookie_name,
        value=raw_csrf,
        max_age=settings.auth_session_ttl_seconds,
        httponly=False,
        secure=settings.auth_cookie_secure,
        samesite=settings.auth_cookie_samesite,
        path="/",
    )
    return svc.to_session_response(user, session, csrf_token=raw_csrf)


@router.post(
    "/auth/logout",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Revoke the current server-side session and clear cookies",
)
def logout(
    request: Request,
    response: Response,
    _user: User = Depends(require_csrf_allow_password_reset),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> None:
    session: UserSession | None = getattr(request.state, "auth_session", None)
    if session is not None:
        AuthService(db, settings).revoke_session(session)
    response.delete_cookie(settings.auth_cookie_name, path="/")
    response.delete_cookie(settings.auth_csrf_cookie_name, path="/")


@router.get(
    "/auth/me",
    response_model=AuthSessionResponse,
    summary="Retrieve the currently authenticated user and session status",
)
def get_me(
    request: Request,
    current_user: User = Depends(get_current_user_allow_password_reset),
    settings: Settings = Depends(get_settings),
) -> AuthSessionResponse:
    session: UserSession = request.state.auth_session
    csrf_cookie = request.cookies.get(settings.auth_csrf_cookie_name)
    return AuthService.to_session_response(current_user, session, csrf_token=csrf_cookie)


@router.post(
    "/auth/change-password",
    response_model=AuthSessionResponse,
    summary="Change the current user's password and clear must_reset_password",
)
def change_password(
    payload: PasswordChangeRequest,
    request: Request,
    current_user: User = Depends(require_csrf_allow_password_reset),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> AuthSessionResponse:
    session: UserSession = request.state.auth_session
    svc = AuthService(db, settings)
    try:
        updated_user = svc.change_password(current_user, payload, current_session=session)
    except AuthError as exc:
        raise _handle_auth_error(exc) from exc
    csrf_cookie = request.cookies.get(settings.auth_csrf_cookie_name)
    return svc.to_session_response(updated_user, session, csrf_token=csrf_cookie)


@router.get(
    "/auth/users",
    response_model=list[UserResponse],
    summary="List all local user accounts (ADMIN only)",
)
def list_users(
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[UserResponse]:
    return AuthService(db, settings).list_users()


@router.post(
    "/auth/users",
    response_model=UserResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a new local user account (ADMIN only)",
)
def create_user(
    payload: UserCreateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UserResponse:
    try:
        return AuthService(db, settings).create_user(payload)
    except AuthError as exc:
        raise _handle_auth_error(exc) from exc


@router.post(
    "/auth/users/{user_id}/reset-password",
    response_model=UserResponse,
    summary="Reset a user's password and revoke active sessions (ADMIN only)",
)
def reset_user_password(
    user_id: uuid.UUID,
    payload: PasswordResetRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UserResponse:
    try:
        return AuthService(db, settings).reset_user_password(user_id, payload)
    except (AuthError, ValueError) as exc:
        if isinstance(exc, AuthError):
            raise _handle_auth_error(exc) from exc
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)
        ) from exc


@router.patch(
    "/auth/users/{user_id}/status",
    response_model=UserResponse,
    summary="Activate, deactivate, or update system role of a user (ADMIN only)",
)
def update_user_status(
    user_id: uuid.UUID,
    payload: UserStatusUpdateRequest,
    _admin: User = Depends(require_admin),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> UserResponse:
    try:
        return AuthService(db, settings).update_user_status(user_id, payload)
    except AuthError as exc:
        raise _handle_auth_error(exc) from exc


@router.get(
    "/projects/{project_id}/my-role",
    response_model=dict[str, str],
    summary="Retrieve the current user's effective role on a project",
)
def get_my_project_role(
    project_id: uuid.UUID,
    actor: User = Depends(require_project_role(ALL_PROJECT_ROLES)),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, str]:
    role = AuthService(db, settings).get_effective_project_role(actor, project_id)
    return {"role": role or ""}


@router.get(
    "/projects/{project_id}/memberships",
    response_model=list[ProjectMembershipResponse],
    summary="List project-scoped memberships (ADMIN or PROJECT_OWNER)",
)
def list_project_memberships(
    project_id: uuid.UUID,
    _actor: User = Depends(require_project_role(OWNER_ROLES)),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> list[ProjectMembershipResponse]:
    return AuthService(db, settings).list_project_memberships(project_id)


@router.post(
    "/projects/{project_id}/memberships",
    response_model=ProjectMembershipResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Assign or update a user's role on a project (ADMIN or PROJECT_OWNER)",
)
def assign_project_membership(
    project_id: uuid.UUID,
    payload: ProjectMembershipRequest,
    actor: User = Depends(require_project_role(OWNER_ROLES)),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> ProjectMembershipResponse:
    try:
        return AuthService(db, settings).assign_project_membership(
            project_id=project_id,
            req=payload,
            granted_by_user_id=actor.id,
        )
    except AuthError as exc:
        raise _handle_auth_error(exc) from exc


@router.delete(
    "/projects/{project_id}/memberships/{user_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Remove a user's membership from a project (ADMIN or PROJECT_OWNER)",
)
def remove_project_membership(
    project_id: uuid.UUID,
    user_id: uuid.UUID,
    _actor: User = Depends(require_project_role(OWNER_ROLES)),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> None:
    try:
        AuthService(db, settings).remove_project_membership(project_id=project_id, user_id=user_id)
    except AuthError as exc:
        raise _handle_auth_error(exc) from exc
