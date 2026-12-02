# Identity, Authentication & Role-Based Access Control (Phase 7)

## 1. Authentication Architecture

ADB uses local, self-contained authentication preserving its local-first architecture:

- **Password Hashing:** `argon2-cffi` (Argon2id) via `app/auth/security.py`. Plaintext passwords are never stored or logged.
- **Sessions:** Opaque cryptographically random tokens (`secrets.token_urlsafe(32)`). Only SHA-256 digests (`token_hash`, `csrf_token_hash`) are persisted in `user_sessions`.
- **Cookies:** HttpOnly session cookie (`adb_session`, configurable `SameSite` and `Secure`) plus double-submit CSRF cookie (`adb_csrf`).
- **CSRF & Origin Protection:** All authenticated state-changing requests (`POST`, `PUT`, `PATCH`, `DELETE`) require `X-CSRF-Token` matching both the CSRF cookie and the session's `csrf_token_hash`, plus `Origin` validation against `cors_origins`.
- **Login Rate Limiting:** `POST /api/v1/auth/login` enforces `auth_login_rate_limit_requests` per `auth_login_rate_limit_window_seconds` and returns generic `"Invalid credentials."` errors on failure.

## 2. Role & Permission Matrix

| Capability | ADMIN | PROJECT_OWNER | CONTRIBUTOR | REVIEWER | VIEWER |
| :--- | :---: | :---: | :---: | :---: | :---: |
| Create/Manage System Users & Password Resets | Yes | No | No | No | No |
| Manage Project Memberships | Yes | Yes | No | No | No |
| Update / Archive / Delete Project | Yes | Yes | No | No | No |
| Create Specifications, Workflows, Acquisitions | Yes | Yes | Yes | No | No |
| Read Projects, Workflows, Artifacts, Downloads | Yes | Yes | Yes | Yes | Yes |
| Import ChatGPT Review Results | Yes | Yes | Yes | Yes | No |
| Accept ChatGPT Reviews & Governance Decisions | Yes | Yes | No | Yes | No |
| Approve / Withdraw Releases | Yes | Yes | No | Yes | No |

## 3. First-Administrator Bootstrap (Local Setup)

No default credentials are shipped, and there is no unauthenticated admin registration endpoint. To bootstrap the first administrator locally:

```bash
cd backend
ADB_AUTH_BOOTSTRAP_ENABLED=true \
ADB_AUTH_BOOTSTRAP_ADMIN_USERNAME=admin \
ADB_AUTH_BOOTSTRAP_ADMIN_EMAIL=admin@example.local \
ADB_AUTH_BOOTSTRAP_ADMIN_PASSWORD='<strong-password>' \
.venv/bin/python -m app.auth.bootstrap
```

Bootstrap refuses to run if `ADB_AUTH_BOOTSTRAP_ENABLED` is not `true` or if any `ADMIN` account already exists.

## 4. Phase 6 Governance Integration

Mutating governance routes derive `actor_id` and `actor_user_id` directly from the authenticated `User` session and ignore client-supplied `operator_id`. Historical Phase 6 records preserve their original `operator_id`/`actor_id` with `actor_user_id=NULL`.

## 5. Migration & Recovery

- Alembic revision `fcf55dd95cc9` adds `users`, `user_sessions`, `project_memberships`, and nullable `actor_user_id` / `withdrawn_by_user_id` columns on governance tables without modifying historical data.
- Password resets (`POST /api/v1/auth/users/{user_id}/reset-password`) and account deactivation (`PATCH /api/v1/auth/users/{user_id}/status`) immediately revoke all active sessions for that user.

