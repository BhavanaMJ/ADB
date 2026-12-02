"""Argon2id password hashing, cryptographic token generation, and normalization helpers."""

import hashlib
import hmac
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_HASHER = PasswordHasher()


def normalize_username(raw: str) -> str:
    """Normalize username to stripped lowercase."""
    clean = raw.strip().lower()
    if not clean or len(clean) < 2 or len(clean) > 64:
        raise ValueError("Username must be between 2 and 64 characters.")
    if any(c.isspace() for c in clean):
        raise ValueError("Username must not contain whitespace.")
    return clean


def normalize_email(raw: str) -> str:
    """Normalize email to stripped lowercase."""
    clean = raw.strip().lower()
    if not clean or "@" not in clean or "." not in clean.split("@", 1)[1]:
        raise ValueError("Invalid email address.")
    return clean


def validate_password_strength(password: str) -> None:
    """Enforce minimum password length without logging the password."""
    if not password or len(password) < 8:
        raise ValueError("Password must be at least 8 characters long.")


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    validate_password_strength(password)
    return _HASHER.hash(password)


def verify_password(password: str, password_hash: str) -> bool:
    """Verify a plaintext password against an Argon2id hash."""
    if not password or not password_hash:
        return False
    try:
        return bool(_HASHER.verify(password_hash, password))
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def generate_opaque_token() -> str:
    """Generate a cryptographically random URL-safe token."""
    return secrets.token_urlsafe(32)


def hash_token(token: str) -> str:
    """Compute SHA-256 hex digest of an opaque session or CSRF token."""
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def constant_time_equals(a: str, b: str) -> bool:
    """Compare two strings in constant time."""
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))

