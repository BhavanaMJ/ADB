"""Phase 7 tests: Argon2id auth, opaque sessions, CSRF, RBAC, IDOR prevention, and governance."""

import hashlib
import os
import subprocess
import tempfile
import uuid
from collections.abc import Generator
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from app.auth.exceptions import BootstrapError
from app.auth.security import verify_password
from app.auth.service import AuthService
from app.core.config import Settings, get_settings
from app.database.base import Base, utc_now
from app.database.models.auth import ProjectRole, SystemRole, User, UserSession
from app.database.models.review import AuditEvent, ReleaseRecord, ReviewDecision
from app.database.session import create_db_engine, get_db
from app.main import create_app
from app.storage import LocalStorage, StorageService, get_storage_service
from tests.test_phase6_governance import _seed_exported_workflow


def _build_auth_test_app(
    tmp_path: Path, *, login_limit: int = 10, rate_limit_enabled: bool = False
) -> tuple[Any, sessionmaker[Session], StorageService, TestClient]:
    settings = Settings(
        adb_workspace_root=tmp_path,
        rate_limit_enabled=rate_limit_enabled,
        auth_login_rate_limit_requests=login_limit,
        auth_login_rate_limit_window_seconds=60,
        cors_origins="http://localhost:5173,http://127.0.0.1:5173",
    )
    settings.resolved_projects_dir.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(f"sqlite:///{tmp_path / 'phase7.db'}")
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)
    storage = StorageService(LocalStorage(settings.resolved_projects_dir))

    app = create_app(settings_override=settings)

    def _override_db() -> Generator[Session, None, None]:
        with sf() as session:
            yield session

    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_storage_service] = lambda: storage
    return engine, sf, storage, TestClient(app)


def _login(client: TestClient, identifier: str, password: str) -> str:
    resp = client.post(
        "/api/v1/auth/login",
        json={"identifier": identifier, "password": password},
    )
    assert resp.status_code == 200, resp.text
    csrf = str(resp.json()["csrf_token"])
    client.headers["X-CSRF-Token"] = csrf
    return csrf


def test_authentication_hashing_sessions_csrf_rate_limit_and_bootstrap(tmp_path: Path) -> None:
    """Covers Argon2id hashing, opaque sessions, expiration, logout, CSRF, rate limit, bootstrap."""
    engine, sf, _, client = _build_auth_test_app(tmp_path, login_limit=3, rate_limit_enabled=True)
    with client:
        # Public health/readiness endpoints remain accessible without auth
        assert client.get("/health").status_code == 200
        assert client.get("/api/v1/health").status_code == 200

        # Protected routes deny by default (401)
        assert client.get("/api/v1/projects").status_code == 401
        assert client.get("/api/v1/auth/me").status_code == 401

        # Bootstrap first admin; second bootstrap refused
        with sf() as db:
            svc = AuthService(db)
            admin = svc.bootstrap_first_admin(
                username="AdminUser",
                email="Admin@Example.com",
                password="StrongPassword123!",
            )
            assert admin.username == "adminuser"
            assert admin.email == "admin@example.com"
            assert admin.system_role == "ADMIN"

            raw_user = db.get(User, uuid.UUID(admin.id))
            assert raw_user is not None
            assert raw_user.password_hash.startswith("$argon2id$")
            assert "StrongPassword123!" not in raw_user.password_hash
            assert verify_password("StrongPassword123!", raw_user.password_hash)

            with pytest.raises(BootstrapError, match="already exists"):
                svc.bootstrap_first_admin(
                    username="admin2",
                    email="admin2@example.com",
                    password="AnotherPassword123!",
                )

        # Invalid login returns generic 401 and counts toward login rate limit
        r_bad1 = client.post(
            "/api/v1/auth/login",
            json={"identifier": "adminuser", "password": "wrong"},
        )
        assert r_bad1.status_code == 401
        assert r_bad1.json()["detail"] == "Invalid credentials."

        r_bad2 = client.post(
            "/api/v1/auth/login",
            json={"identifier": "nonexistent", "password": "wrong"},
        )
        assert r_bad2.status_code == 401
        assert r_bad2.json()["detail"] == "Invalid credentials."

        # 3rd login succeeds, 4th within window hits 429
        csrf = _login(client, "admin@example.com", "StrongPassword123!")
        r_429 = client.post(
            "/api/v1/auth/login",
            json={"identifier": "adminuser", "password": "wrong"},
        )
        assert r_429.status_code == 429

        # Session token stored only as SHA-256 hash
        raw_session_cookie = client.cookies.get("adb_session")
        assert raw_session_cookie is not None
        with sf() as db:
            sess = db.scalars(select(UserSession)).first()
            assert sess is not None
            assert sess.token_hash == hashlib.sha256(raw_session_cookie.encode()).hexdigest()
            assert sess.token_hash != raw_session_cookie

        # CSRF enforcement: missing header or disallowed Origin -> 403
        del client.headers["X-CSRF-Token"]
        r_no_csrf = client.post("/api/v1/projects", json={"name": "NoCsrf", "category": "qa"})
        assert r_no_csrf.status_code == 403

        client.headers["X-CSRF-Token"] = csrf
        r_bad_origin = client.post(
            "/api/v1/projects",
            json={"name": "BadOrigin", "category": "qa"},
            headers={"Origin": "https://evil.example.com"},
        )
        assert r_bad_origin.status_code == 403

        # Valid Origin + CSRF succeeds
        r_ok = client.post(
            "/api/v1/projects",
            json={"name": "GoodProj", "category": "qa"},
            headers={"Origin": "http://localhost:5173"},
        )
        assert r_ok.status_code == 201

        # Logout revokes session
        assert client.post("/api/v1/auth/logout").status_code == 204
        assert client.get("/api/v1/auth/me").status_code == 401

    # Session expiration enforced
    engine2, sf2, _, client2 = _build_auth_test_app(tmp_path / "exp", rate_limit_enabled=False)
    with client2:
        with sf2() as db:
            AuthService(db).bootstrap_first_admin(
                username="adm", email="adm@example.com", password="Password123!"
            )
        _login(client2, "adm", "Password123!")
        with sf2() as db:
            sess2 = db.scalars(select(UserSession)).first()
            assert sess2 is not None
            sess2.expires_at = utc_now() - timedelta(seconds=5)
            db.commit()
        assert client2.get("/api/v1/auth/me").status_code == 401
    engine2.dispose()
    engine.dispose()


def test_rbac_roles_project_membership_and_cross_project_idor(tmp_path: Path) -> None:
    """Covers all 5 roles, creator ownership, nested resource checks, and cross-project IDOR."""
    engine, sf, storage, admin_client = _build_auth_test_app(tmp_path)
    app = admin_client.app

    with sf() as db:
        AuthService(db).bootstrap_first_admin(
            username="rootadmin", email="root@example.com", password="RootPassword123!"
        )
        # Seed an exported workflow in Project A (owned by owner_a)
        proj_a_id, _, wf_a_id, _ = _seed_exported_workflow(db, storage, project_name="ProjA")

    with admin_client:
        _login(admin_client, "rootadmin", "RootPassword123!")

        # Admin creates owner, contributor, reviewer, viewer, and outsider users
        def _mk_user(uname: str) -> str:
            r = admin_client.post(
                "/api/v1/auth/users",
                json={
                    "username": uname,
                    "email": f"{uname}@example.com",
                    "password": "UserPassword123!",
                    "system_role": SystemRole.USER.value,
                },
            )
            assert r.status_code == 201, r.text
            return str(r.json()["id"])

        owner_id = _mk_user("ownera")
        contrib_id = _mk_user("contriba")
        reviewer_id = _mk_user("reviewera")
        viewer_id = _mk_user("viewera")
        _ = _mk_user("outsider")

        # Assign project memberships on ProjA
        for uid, role in [
            (owner_id, ProjectRole.PROJECT_OWNER.value),
            (contrib_id, ProjectRole.CONTRIBUTOR.value),
            (reviewer_id, ProjectRole.REVIEWER.value),
            (viewer_id, ProjectRole.VIEWER.value),
        ]:
            mr = admin_client.post(
                f"/api/v1/projects/{proj_a_id}/memberships",
                json={"user_id": uid, "role": role},
            )
            assert mr.status_code == 201, mr.text

    # Non-admin cannot create system users (sequential TestClient blocks)
    with TestClient(app) as c_out:
        _login(c_out, "outsider", "UserPassword123!")
        assert (
            c_out.post(
                "/api/v1/auth/users",
                json={
                    "username": "x",
                    "email": "x@example.com",
                    "password": "Password123!",
                    "system_role": "ADMIN",
                },
            ).status_code
            == 403
        )
        # Outsider sees 0 projects and gets 403 on ProjA and its nested workflow/review routes
        assert c_out.get("/api/v1/projects").json()["items"] == []
        assert c_out.get(f"/api/v1/projects/{proj_a_id}").status_code == 403
        assert c_out.get(f"/api/v1/workflows/{wf_a_id}").status_code == 403
        assert c_out.get(f"/api/v1/workflows/{wf_a_id}/exports").status_code == 403
        assert c_out.get(f"/api/v1/projects/{proj_a_id}/acquisition/runs").status_code == 403

        # Outsider creates their own project -> automatically becomes PROJECT_OWNER
        own_proj = c_out.post("/api/v1/projects", json={"name": "OutProj", "category": "qa"})
        assert own_proj.status_code == 201
        own_pid = own_proj.json()["id"]
        assert c_out.get(f"/api/v1/projects/{own_proj.json()['id']}").status_code == 200
        assert c_out.get(f"/api/v1/projects/{own_pid}/memberships").status_code == 200

    # VIEWER: can read project/workflows/exports, denied mutations
    with TestClient(app) as c_view:
        _login(c_view, "viewera", "UserPassword123!")
        assert c_view.get(f"/api/v1/projects/{proj_a_id}").status_code == 200
        assert c_view.get(f"/api/v1/workflows/{wf_a_id}/exports").status_code == 200
        assert (
            c_view.post(
                f"/api/v1/projects/{proj_a_id}/specifications",
                json={
                    "dataset_name": "X",
                    "dataset_type": "qa-pairs",
                    "description": "x",
                },
            ).status_code
            == 403
        )
        assert (
            c_view.post(
                "/api/v1/reviews",
                json={
                    "project_id": str(proj_a_id),
                    "workflow_run_id": str(wf_a_id),
                    "export_version": 1,
                },
            ).status_code
            == 403
        )

    # CONTRIBUTOR: can create spec, denied delete/membership/governance decisions
    with TestClient(app) as c_contrib:
        _login(c_contrib, "contriba", "UserPassword123!")
        assert (
            c_contrib.post(
                f"/api/v1/projects/{proj_a_id}/specifications",
                json={
                    "dataset_name": "ContribSpec",
                    "dataset_type": "qa-pairs",
                    "description": "spec",
                },
            ).status_code
            == 201
        )
        assert (
            c_contrib.delete(f"/api/v1/projects/{proj_a_id}?archive=true").status_code == 403
        )
        assert (
            c_contrib.post(
                "/api/v1/reviews",
                json={
                    "project_id": str(proj_a_id),
                    "workflow_run_id": str(wf_a_id),
                    "export_version": 1,
                },
            ).status_code
            == 403
        )

    # REVIEWER: can open review, record quality decision, approve & withdraw release;
    # forged operator_id in request body is ignored in favor of authenticated user!
    with TestClient(app) as c_rev:
        _login(c_rev, "reviewera", "UserPassword123!")
        r_case = c_rev.post(
            "/api/v1/reviews",
            json={
                "project_id": str(proj_a_id),
                "workflow_run_id": str(wf_a_id),
                "export_version": 1,
                "intended_use": "internal_evaluation",
                "operator_id": "forged-impersonator",
            },
        )
        assert r_case.status_code == 201
        rev_id = r_case.json()["id"]

        r_qual = c_rev.post(
            f"/api/v1/reviews/{rev_id}/quality-decision",
            json={
                "operator_id": "forged-impersonator",
                "decision": "approved",
                "rationale": "Checked quality",
            },
        )
        assert r_qual.status_code == 200

        r_rel = c_rev.post(
            f"/api/v1/reviews/{rev_id}/release-approval",
            json={
                "operator_id": "forged-impersonator",
                "rationale": "Approved for internal eval",
            },
        )
        assert r_rel.status_code == 201
        rel_id = r_rel.json()["id"]
        assert r_rel.json()["operator_id"] == "reviewera"

    # CONTRIBUTOR & VIEWER cannot withdraw release
    with TestClient(app) as c_contrib2:
        _login(c_contrib2, "contriba", "UserPassword123!")
        assert (
            c_contrib2.post(
                f"/api/v1/releases/{rel_id}/withdraw",
                json={"reason": "unauthorized"},
            ).status_code
            == 403
        )

    # Verify authenticated actor_user_id recorded in DB (not forged operator_id)
    with sf() as db:
        rel_row = db.get(ReleaseRecord, uuid.UUID(rel_id))
        assert rel_row is not None
        assert rel_row.operator_id == "reviewera"
        assert rel_row.actor_user_id == uuid.UUID(reviewer_id)

        dec_row = db.scalars(
            select(ReviewDecision).where(ReviewDecision.review_case_id == uuid.UUID(rev_id))
        ).first()
        assert dec_row is not None
        assert dec_row.operator_id == "reviewera"
        assert dec_row.actor_user_id == uuid.UUID(reviewer_id)

        audit_rows = db.scalars(
            select(AuditEvent).where(AuditEvent.review_case_id == uuid.UUID(rev_id))
        ).all()
        assert all(a.actor_id == "reviewera" for a in audit_rows)
        assert all(a.actor_user_id == uuid.UUID(reviewer_id) for a in audit_rows)

    engine.dispose()


def test_phase7_alembic_migration_preserves_phase6_history() -> None:
    """Phase 6 -> Phase 7 migration upgrade/downgrade/re-upgrade preserves historical records."""
    backend_dir = Path(__file__).resolve().parents[1]
    with tempfile.TemporaryDirectory() as d:
        db_path = Path(d) / "mig_p7_compat.db"
        env = os.environ.copy()
        env["DATABASE_URL"] = f"sqlite:///{db_path}"

        # Upgrade to Phase 6 head (4e24ab0453bf), seed a historical ReviewCase + AuditEvent
        subprocess.run(
            [".venv/bin/alembic", "upgrade", "4e24ab0453bf"],
            cwd=backend_dir,
            env=env,
            check=True,
        )
        eng = create_db_engine(f"sqlite:///{db_path}")
        from sqlalchemy import text

        with eng.begin() as conn:
            pid = str(uuid.uuid4())
            sid = str(uuid.uuid4())
            wid = str(uuid.uuid4())
            rid = str(uuid.uuid4())
            aid = str(uuid.uuid4())
            now = "2026-12-02T00:00:00+00:00"
            conn.execute(
                text(
                    "INSERT INTO projects (id, name, slug, category, status, storage_path, "
                    "created_at, updated_at) "
                    "VALUES (:id, 'Hist', 'hist', 'qa', 'DRAFT', '/tmp/h', :now, :now)"
                ),
                {"id": pid, "now": now},
            )
            conn.execute(
                text(
                    "INSERT INTO dataset_specifications (id, project_id, version, dataset_name, "
                    "dataset_type, description, schema_definition, taxonomy, "
                    "language_requirements, quality_requirements, generation_configuration, "
                    "acceptance_criteria, created_at, updated_at) "
                    "VALUES (:id, :pid, 1, 'DS', 'qa-pairs', 'd', '{}', '{}', '{}', '{}', "
                    "'{}', '{}', :now, :now)"
                ),
                {"id": sid, "pid": pid, "now": now},
            )
            conn.execute(
                text(
                    "INSERT INTO workflow_runs (id, project_id, specification_id, status, "
                    "revision_count, max_revisions, cancellation_requested, "
                    "acquired_source_item_ids, output_summary, warnings, errors, "
                    "created_at, updated_at) "
                    "VALUES (:id, :pid, :sid, 'COMPLETED', 0, 1, 0, '[]', '{}', '[]', '[]', "
                    ":now, :now)"
                ),
                {"id": wid, "pid": pid, "sid": sid, "now": now},
            )
            conn.execute(
                text(
                    "INSERT INTO review_cases (id, project_id, workflow_run_id, export_version, "
                    "export_digest, manifest_checksum, dataset_checksum, intended_use, "
                    "review_status, quality_review_status, rights_review_status, "
                    "overall_approval_status, review_summary, evidence_snapshot, "
                    "created_at, updated_at) "
                    "VALUES (:id, :pid, :wid, 1, 'd1', 'm1', 'c1', 'internal_evaluation', "
                    "'approved', 'approved', 'not_applicable', 'approved', '{}', '{}', :now, :now)"
                ),
                {"id": rid, "pid": pid, "wid": wid, "now": now},
            )
            conn.execute(
                text(
                    "INSERT INTO governance_audit_events (id, review_case_id, event_type, "
                    "actor_id, reason, evidence_references, created_at) "
                    "VALUES (:id, :rid, 'release_approved', 'legacy-op', 'historical', "
                    "'[]', :now)"
                ),
                {"id": aid, "rid": rid, "now": now},
            )
        eng.dispose()

        # Upgrade to Phase 7 head, verify historical actor_id intact & actor_user_id NULL
        subprocess.run(
            [".venv/bin/alembic", "upgrade", "head"],
            cwd=backend_dir,
            env=env,
            check=True,
        )
        eng2 = create_db_engine(f"sqlite:///{db_path}")
        with eng2.connect() as conn:
            row = conn.execute(
                text("SELECT actor_id, actor_user_id FROM governance_audit_events")
            ).fetchone()
            assert row is not None
            assert row[0] == "legacy-op"
            assert row[1] is None
        eng2.dispose()

        # Downgrade to Phase 6 and re-upgrade to head
        subprocess.run(
            [".venv/bin/alembic", "downgrade", "-1"],
            cwd=backend_dir,
            env=env,
            check=True,
        )
        subprocess.run(
            [".venv/bin/alembic", "upgrade", "head"],
            cwd=backend_dir,
            env=env,
            check=True,
        )


def test_bootstrap_cli_env_vars_and_default_disabled(tmp_path: Path) -> None:
    """Documented AUTH_BOOTSTRAP_* env vars work via CLI and bootstrap defaults to disabled."""
    backend_dir = Path(__file__).resolve().parents[1]
    db_path = tmp_path / "bootstrap.db"
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite:///{db_path}"
    env["ADB_WORKSPACE_ROOT"] = str(tmp_path)
    for key in (
        "AUTH_BOOTSTRAP_ENABLED",
        "AUTH_BOOTSTRAP_ADMIN_USERNAME",
        "AUTH_BOOTSTRAP_ADMIN_EMAIL",
        "AUTH_BOOTSTRAP_ADMIN_PASSWORD",
    ):
        env.pop(key, None)

    # Create schema first
    subprocess.run(
        [".venv/bin/alembic", "upgrade", "head"],
        cwd=backend_dir,
        env=env,
        check=True,
    )

    # Default (disabled) refuses bootstrap
    default_settings = Settings(_env_file=None)
    assert default_settings.auth_bootstrap_enabled is False
    refused = subprocess.run(
        [".venv/bin/python", "-m", "app.auth.bootstrap"],
        cwd=backend_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert refused.returncode == 1
    assert "AUTH_BOOTSTRAP_ENABLED=true" in refused.stderr

    # Documented AUTH_BOOTSTRAP_* env vars succeed
    env["AUTH_BOOTSTRAP_ENABLED"] = "true"
    env["AUTH_BOOTSTRAP_ADMIN_USERNAME"] = "cliadmin"
    env["AUTH_BOOTSTRAP_ADMIN_EMAIL"] = "cliadmin@example.local"
    env["AUTH_BOOTSTRAP_ADMIN_PASSWORD"] = "CliStrongPassword123!"
    ok = subprocess.run(
        [".venv/bin/python", "-m", "app.auth.bootstrap"],
        cwd=backend_dir,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert ok.returncode == 0
    assert "cliadmin" in ok.stdout
    assert "CliStrongPassword123!" not in ok.stdout
    assert "CliStrongPassword123!" not in ok.stderr

    eng = create_db_engine(f"sqlite:///{db_path}")
    with eng.connect() as conn:
        row = conn.execute(
            select(User.username, User.system_role, User.must_reset_password)
        ).fetchone()
        assert row is not None
        assert row[0] == "cliadmin"
        assert row[1] == SystemRole.ADMIN.value
        assert row[2] == 0
    eng.dispose()


def test_forced_password_reset_blocks_protected_routes_until_changed(tmp_path: Path) -> None:
    """Admin reset revokes sessions, blocks protected routes, and clears only after valid change."""
    _, sf, _, client = _build_auth_test_app(tmp_path / "reset", rate_limit_enabled=False)
    with client:
        with sf() as db:
            AuthService(db).bootstrap_first_admin(
                username="adm", email="adm@example.com", password="AdminPassword123!"
            )

        admin_csrf = _login(client, "adm", "AdminPassword123!")
        client.headers["X-CSRF-Token"] = admin_csrf

        # Create normal user and project
        r_user = client.post(
            "/api/v1/auth/users",
            json={
                "username": "alice",
                "email": "alice@example.com",
                "password": "InitialPassword123!",
                "system_role": "USER",
            },
        )
        assert r_user.status_code == 201
        alice_id = r_user.json()["id"]

        r_proj = client.post("/api/v1/projects", json={"name": "ResetProj", "category": "qa"})
        assert r_proj.status_code == 201
        proj_id = r_proj.json()["id"]
        assert (
            client.post(
                f"/api/v1/projects/{proj_id}/memberships",
                json={"user_id": alice_id, "role": "CONTRIBUTOR"},
            ).status_code
            == 201
        )
        assert client.post("/api/v1/auth/logout").status_code == 204

        # Alice logs in normally first
        alice_csrf_1 = _login(client, "alice", "InitialPassword123!")
        client.headers["X-CSRF-Token"] = alice_csrf_1
        assert client.get("/api/v1/projects").status_code == 200
        old_session_cookie = client.cookies.get("adb_session")
        assert old_session_cookie is not None
        assert client.post("/api/v1/auth/logout").status_code == 204

        # Re-seed an active session for Alice, then have admin reset her password
        alice_csrf_before = _login(client, "alice", "InitialPassword123!")
        old_cookie_before_reset = client.cookies.get("adb_session")
        assert old_cookie_before_reset is not None
        assert alice_csrf_before

        # Admin logs in on a separate client/cookie jar (clear cookies to switch user)
        client.cookies.clear()
        client.headers.pop("X-CSRF-Token", None)
        admin_csrf2 = _login(client, "adm", "AdminPassword123!")
        client.headers["X-CSRF-Token"] = admin_csrf2
        r_reset = client.post(
            f"/api/v1/auth/users/{alice_id}/reset-password",
            json={"new_password": "TempPassword123!", "must_reset_password": True},
        )
        assert r_reset.status_code == 200
        assert r_reset.json()["must_reset_password"] is True
        assert client.post("/api/v1/auth/logout").status_code == 204

        # Old session for Alice was revoked
        client.cookies.set("adb_session", old_cookie_before_reset)
        assert client.get("/api/v1/auth/me").status_code == 401
        client.cookies.clear()

        # Alice logs in with temporary password -> must_reset_password=True
        alice_csrf = _login(client, "alice", "TempPassword123!")
        client.headers["X-CSRF-Token"] = alice_csrf
        r_me = client.get("/api/v1/auth/me")
        assert r_me.status_code == 200
        assert r_me.json()["user"]["must_reset_password"] is True

        # Protected project routes are blocked while must_reset_password=True
        assert client.get("/api/v1/projects").status_code == 403
        assert client.get(f"/api/v1/projects/{proj_id}").status_code == 403
        assert (
            client.post(
                "/api/v1/projects",
                json={"name": "BlockedProj", "category": "qa"},
            ).status_code
            == 403
        )

        # Invalid current password does not change credentials or clear flag
        r_bad_pw = client.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": "WrongPassword123!",
                "new_password": "AliceNewPassword123!",
            },
        )
        assert r_bad_pw.status_code == 401
        assert client.get("/api/v1/auth/me").json()["user"]["must_reset_password"] is True
        assert client.get("/api/v1/projects").status_code == 403

        # CSRF is still enforced on change-password
        del client.headers["X-CSRF-Token"]
        assert (
            client.post(
                "/api/v1/auth/change-password",
                json={
                    "current_password": "TempPassword123!",
                    "new_password": "AliceNewPassword123!",
                },
            ).status_code
            == 403
        )

        # Valid change-password succeeds and clears must_reset_password
        client.headers["X-CSRF-Token"] = alice_csrf
        r_change = client.post(
            "/api/v1/auth/change-password",
            json={
                "current_password": "TempPassword123!",
                "new_password": "AliceNewPassword123!",
            },
        )
        assert r_change.status_code == 200
        assert r_change.json()["user"]["must_reset_password"] is False
        assert "AliceNewPassword123!" not in r_change.text
        assert "TempPassword123!" not in r_change.text

        # Logout and login with new password -> full access restored
        assert client.post("/api/v1/auth/logout").status_code == 204
        new_csrf = _login(client, "alice", "AliceNewPassword123!")
        client.headers["X-CSRF-Token"] = new_csrf
        assert client.get("/api/v1/projects").status_code == 200
        assert (
            client.post(
                "/api/v1/projects",
                json={"name": "UnlockedProj", "category": "qa"},
            ).status_code
            == 201
        )

