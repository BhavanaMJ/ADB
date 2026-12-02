"""Pydantic v2 contracts for Phase 7 authentication, user management, and memberships."""

from pydantic import BaseModel, Field

from app.database.models.auth import ProjectRole, SystemRole


class LoginRequest(BaseModel):
    """Local credential login payload."""

    identifier: str = Field(min_length=1, max_length=255)
    password: str = Field(min_length=1, max_length=256)


class UserCreateRequest(BaseModel):
    """Administrator-only user creation payload."""

    username: str = Field(min_length=2, max_length=64)
    email: str = Field(min_length=3, max_length=255)
    display_name: str = Field(default="", max_length=128)
    password: str = Field(min_length=8, max_length=256)
    system_role: SystemRole = SystemRole.USER


class PasswordResetRequest(BaseModel):
    """Administrator-only password reset payload."""

    new_password: str = Field(min_length=8, max_length=256)
    must_reset_password: bool = True


class PasswordChangeRequest(BaseModel):
    """Authenticated user password-change payload."""

    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=8, max_length=256)


class UserStatusUpdateRequest(BaseModel):
    """Administrator-only active/role update payload."""

    is_active: bool | None = None
    system_role: SystemRole | None = None


class ProjectMembershipRequest(BaseModel):
    """Assign or update a user's project-scoped role."""

    user_id: str = Field(min_length=1)
    role: ProjectRole


class UserResponse(BaseModel):
    """Public user representation (never includes password_hash)."""

    id: str
    username: str
    email: str
    display_name: str
    system_role: str
    is_active: bool
    must_reset_password: bool
    created_at: str


class AuthSessionResponse(BaseModel):
    """Current authenticated session summary."""

    user: UserResponse
    csrf_token: str | None = None
    expires_at: str


class ProjectMembershipResponse(BaseModel):
    """Serialized project membership entry."""

    id: str
    project_id: str
    user_id: str
    username: str
    email: str
    display_name: str
    role: str
    created_at: str

