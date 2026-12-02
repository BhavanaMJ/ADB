"""Shared test helpers for authenticating TestClient instances via real Phase 7 auth."""

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.auth.service import AuthService


def authenticate_client_as_admin(
    client: TestClient,
    session_factory: sessionmaker[Session],
    *,
    username: str = "testadmin",
    email: str = "testadmin@example.com",
    password: str = "TestAdminPass123!",
) -> None:
    """Bootstrap an admin if none exists, log in via /api/v1/auth/login, and attach CSRF."""
    with session_factory() as db:
        svc = AuthService(db)
        from sqlalchemy import select

        from app.database.models.auth import SystemRole, User

        existing = db.scalars(
            select(User).where(User.system_role == SystemRole.ADMIN.value)
        ).first()
        if existing is None:
            svc.bootstrap_first_admin(username=username, email=email, password=password)
            id_to_use = username
        else:
            id_to_use = existing.username

    resp = client.post(
        "/api/v1/auth/login",
        json={"identifier": id_to_use, "password": password},
    )
    assert resp.status_code == 200, resp.text
    csrf = resp.json().get("csrf_token")
    if csrf:
        client.headers["X-CSRF-Token"] = csrf
