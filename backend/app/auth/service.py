"""Service layer for Phase 7 authentication, sessions, user admin, and project memberships."""

import logging
import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.exceptions import (
    AuthenticationFailedError,
    BootstrapError,
    SessionExpiredError,
    UserConflictError,
    UserNotFoundError,
)
from app.auth.models import (
    AuthSessionResponse,
    PasswordChangeRequest,
    PasswordResetRequest,
    ProjectMembershipRequest,
    ProjectMembershipResponse,
    UserCreateRequest,
    UserResponse,
    UserStatusUpdateRequest,
)
from app.auth.security import (
    generate_opaque_token,
    hash_password,
    hash_token,
    normalize_email,
    normalize_username,
    verify_password,
)
from app.core.config import Settings, get_settings
from app.database.base import utc_now
from app.database.models.auth import (
    ProjectMembership,
    ProjectRole,
    SystemRole,
    User,
    UserSession,
)
from app.database.models.project import Project

logger = logging.getLogger(__name__)


class AuthService:
    """Manages local user accounts, Argon2id credentials, opaque sessions, and RBAC."""

    def __init__(self, db: Session, settings: Settings | None = None) -> None:
        self._db = db
        self._settings = settings or get_settings()

    def bootstrap_first_admin(
        self,
        *,
        username: str,
        email: str,
        password: str,
        display_name: str = "Administrator",
    ) -> UserResponse:
        """Create the initial ADMIN account; refuses if any ADMIN already exists."""
        existing_admin = self._db.scalars(
            select(User).where(User.system_role == SystemRole.ADMIN.value)
        ).first()
        if existing_admin is not None:
            raise BootstrapError("An administrator account already exists; bootstrap refused.")

        norm_user = normalize_username(username)
        norm_email = normalize_email(email)
        self._ensure_unique_user(norm_user, norm_email)

        user = User(
            username=norm_user,
            email=norm_email,
            display_name=display_name.strip() or norm_user,
            password_hash=hash_password(password),
            system_role=SystemRole.ADMIN.value,
            is_active=True,
            must_reset_password=False,
        )
        self._db.add(user)
        self._db.commit()
        self._db.refresh(user)
        logger.info("Bootstrapped initial administrator username=%s", user.username)
        return self.to_user_response(user)

    def authenticate(
        self, *, identifier: str, password: str
    ) -> tuple[User, str, str, UserSession]:
        """Verify credentials and issue a new server-side opaque session + CSRF token."""
        clean_id = identifier.strip().lower()
        user = self._db.scalars(
            select(User).where((User.username == clean_id) | (User.email == clean_id))
        ).first()
        if user is None or not user.is_active or not verify_password(password, user.password_hash):
            raise AuthenticationFailedError("Invalid credentials.")

        raw_session_token = generate_opaque_token()
        raw_csrf_token = generate_opaque_token()
        now = utc_now()
        session = UserSession(
            user_id=user.id,
            token_hash=hash_token(raw_session_token),
            csrf_token_hash=hash_token(raw_csrf_token),
            expires_at=now + timedelta(seconds=self._settings.auth_session_ttl_seconds),
            last_seen_at=now,
        )
        self._db.add(session)
        self._db.commit()
        self._db.refresh(session)
        logger.info("Authenticated user_id=%s", user.id)
        return user, raw_session_token, raw_csrf_token, session

    def validate_session(self, raw_token: str) -> tuple[User, UserSession]:
        """Validate an opaque session token against persisted hashed sessions."""
        if not raw_token:
            raise SessionExpiredError("Authentication required.")
        token_digest = hash_token(raw_token)
        session = self._db.scalars(
            select(UserSession).where(UserSession.token_hash == token_digest)
        ).first()
        if session is None or session.revoked_at is not None:
            raise SessionExpiredError("Session is invalid or revoked.")
        now = utc_now()
        if session.expires_at <= now:
            raise SessionExpiredError("Session has expired.")

        user = self._db.get(User, session.user_id)
        if user is None or not user.is_active:
            raise SessionExpiredError("User account is inactive or missing.")

        session.last_seen_at = now
        self._db.commit()
        return user, session

    def revoke_session(self, session: UserSession) -> None:
        """Revoke an active session (logout)."""
        session.revoked_at = utc_now()
        self._db.commit()

    def revoke_all_user_sessions(self, user_id: uuid.UUID) -> None:
        """Revoke all active sessions belonging to `user_id`."""
        now = utc_now()
        sessions = self._db.scalars(
            select(UserSession).where(
                UserSession.user_id == user_id,
                UserSession.revoked_at.is_(None),
            )
        ).all()
        for sess in sessions:
            sess.revoked_at = now

    def create_user(self, req: UserCreateRequest) -> UserResponse:
        """Create a new local user (ADMIN operation)."""
        try:
            norm_user = normalize_username(req.username)
            norm_email = normalize_email(req.email)
            pw_hash = hash_password(req.password)
        except ValueError as exc:
            raise UserConflictError(str(exc)) from exc

        self._ensure_unique_user(norm_user, norm_email)
        user = User(
            username=norm_user,
            email=norm_email,
            display_name=req.display_name.strip() or norm_user,
            password_hash=pw_hash,
            system_role=req.system_role.value,
            is_active=True,
            must_reset_password=False,
        )
        self._db.add(user)
        self._db.commit()
        self._db.refresh(user)
        return self.to_user_response(user)

    def list_users(self) -> list[UserResponse]:
        users = self._db.scalars(select(User).order_by(User.created_at.asc())).all()
        return [self.to_user_response(u) for u in users]

    def reset_user_password(
        self, user_id: uuid.UUID, req: PasswordResetRequest
    ) -> UserResponse:
        user = self._db.get(User, user_id)
        if user is None:
            raise UserNotFoundError(f"User {user_id} not found.")
        user.password_hash = hash_password(req.new_password)
        user.must_reset_password = req.must_reset_password
        self.revoke_all_user_sessions(user.id)
        self._db.commit()
        self._db.refresh(user)
        return self.to_user_response(user)

    def change_password(
        self,
        user: User,
        req: PasswordChangeRequest,
        *,
        current_session: UserSession | None = None,
    ) -> User:
        """Verify current password, update hash, and clear must_reset_password."""
        if not verify_password(req.current_password, user.password_hash):
            raise AuthenticationFailedError("Current password is incorrect.")
        user.password_hash = hash_password(req.new_password)
        user.must_reset_password = False
        now = utc_now()
        other_sessions = self._db.scalars(
            select(UserSession).where(
                UserSession.user_id == user.id,
                UserSession.revoked_at.is_(None),
            )
        ).all()
        for sess in other_sessions:
            if current_session is None or sess.id != current_session.id:
                sess.revoked_at = now
        self._db.commit()
        self._db.refresh(user)
        logger.info("Changed password for user_id=%s", user.id)
        return user

    def update_user_status(
        self, user_id: uuid.UUID, req: UserStatusUpdateRequest
    ) -> UserResponse:
        user = self._db.get(User, user_id)
        if user is None:
            raise UserNotFoundError(f"User {user_id} not found.")
        if req.is_active is not None:
            user.is_active = req.is_active
            if not req.is_active:
                self.revoke_all_user_sessions(user.id)
        if req.system_role is not None:
            user.system_role = req.system_role.value
        self._db.commit()
        self._db.refresh(user)
        return self.to_user_response(user)

    def assign_project_membership(
        self,
        *,
        project_id: uuid.UUID,
        req: ProjectMembershipRequest,
        granted_by_user_id: uuid.UUID | None,
    ) -> ProjectMembershipResponse:
        project = self._db.get(Project, project_id)
        if project is None:
            raise UserNotFoundError(f"Project {project_id} not found.")
        try:
            target_user_id = uuid.UUID(req.user_id)
        except ValueError as exc:
            raise UserNotFoundError(f"Invalid user_id: {req.user_id!r}") from exc
        user = self._db.get(User, target_user_id)
        if user is None:
            raise UserNotFoundError(f"User {req.user_id} not found.")

        existing = self._db.scalars(
            select(ProjectMembership).where(
                ProjectMembership.project_id == project_id,
                ProjectMembership.user_id == target_user_id,
            )
        ).first()
        if existing is not None:
            existing.role = req.role.value
            existing.granted_by_user_id = granted_by_user_id
            membership = existing
        else:
            membership = ProjectMembership(
                project_id=project_id,
                user_id=target_user_id,
                role=req.role.value,
                granted_by_user_id=granted_by_user_id,
            )
            self._db.add(membership)
        self._db.commit()
        self._db.refresh(membership)
        return self._to_membership_response(membership, user)

    def ensure_creator_ownership(self, *, project_id: uuid.UUID, user_id: uuid.UUID) -> None:
        """Assign PROJECT_OWNER membership to a newly created project's creator."""
        existing = self._db.scalars(
            select(ProjectMembership).where(
                ProjectMembership.project_id == project_id,
                ProjectMembership.user_id == user_id,
            )
        ).first()
        if existing is None:
            self._db.add(
                ProjectMembership(
                    project_id=project_id,
                    user_id=user_id,
                    role=ProjectRole.PROJECT_OWNER.value,
                    granted_by_user_id=user_id,
                )
            )
            self._db.commit()

    def list_project_memberships(self, project_id: uuid.UUID) -> list[ProjectMembershipResponse]:
        rows = self._db.scalars(
            select(ProjectMembership)
            .where(ProjectMembership.project_id == project_id)
            .order_by(ProjectMembership.created_at.asc())
        ).all()
        results: list[ProjectMembershipResponse] = []
        for row in rows:
            user = self._db.get(User, row.user_id)
            if user is not None:
                results.append(self._to_membership_response(row, user))
        return results

    def remove_project_membership(
        self, *, project_id: uuid.UUID, user_id: uuid.UUID
    ) -> None:
        row = self._db.scalars(
            select(ProjectMembership).where(
                ProjectMembership.project_id == project_id,
                ProjectMembership.user_id == user_id,
            )
        ).first()
        if row is None:
            raise UserNotFoundError("Project membership not found.")
        self._db.delete(row)
        self._db.commit()

    def get_user_project_ids(self, user: User) -> list[uuid.UUID] | None:
        """Return None for ADMIN (all projects) or list of project UUIDs for non-admin."""
        if user.system_role == SystemRole.ADMIN.value:
            return None
        rows = self._db.scalars(
            select(ProjectMembership.project_id).where(ProjectMembership.user_id == user.id)
        ).all()
        return list(rows)

    def get_effective_project_role(
        self, user: User, project_id: uuid.UUID
    ) -> str | None:
        if user.system_role == SystemRole.ADMIN.value:
            return SystemRole.ADMIN.value
        row = self._db.scalars(
            select(ProjectMembership).where(
                ProjectMembership.project_id == project_id,
                ProjectMembership.user_id == user.id,
            )
        ).first()
        return row.role if row is not None else None

    def _ensure_unique_user(self, username: str, email: str) -> None:
        dup_user = self._db.scalars(select(User).where(User.username == username)).first()
        if dup_user is not None:
            raise UserConflictError(f"Username {username!r} is already registered.")
        dup_email = self._db.scalars(select(User).where(User.email == email)).first()
        if dup_email is not None:
            raise UserConflictError(f"Email {email!r} is already registered.")

    @staticmethod
    def to_user_response(user: User) -> UserResponse:
        return UserResponse(
            id=str(user.id),
            username=user.username,
            email=user.email,
            display_name=user.display_name,
            system_role=user.system_role,
            is_active=user.is_active,
            must_reset_password=user.must_reset_password,
            created_at=user.created_at.isoformat(),
        )

    @staticmethod
    def to_session_response(
        user: User, session: UserSession, *, csrf_token: str | None = None
    ) -> AuthSessionResponse:
        return AuthSessionResponse(
            user=AuthService.to_user_response(user),
            csrf_token=csrf_token,
            expires_at=session.expires_at.isoformat(),
        )

    @staticmethod
    def _to_membership_response(
        membership: ProjectMembership, user: User
    ) -> ProjectMembershipResponse:
        return ProjectMembershipResponse(
            id=str(membership.id),
            project_id=str(membership.project_id),
            user_id=str(membership.user_id),
            username=user.username,
            email=user.email,
            display_name=user.display_name,
            role=membership.role,
            created_at=membership.created_at.isoformat(),
        )

