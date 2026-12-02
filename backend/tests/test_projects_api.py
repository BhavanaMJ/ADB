"""End-to-end API tests for projects, specifications, storage, and LLM endpoints."""

import uuid
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.api.projects import get_project_service
from app.core.config import Settings, get_settings
from app.database.base import Base
from app.database.session import create_db_engine, get_db
from app.llm import (
    LLMProvider,
    LLMProviderName,
    ModelRouter,
    OllamaProvider,
    OpenRouterProvider,
    get_model_router,
)
from app.main import create_app
from app.services.project_service import ProjectService
from app.storage.local_storage import LocalStorage
from app.storage.storage_service import StorageService
from tests.auth_helpers import authenticate_client_as_admin
from worker import WorkflowWorker


@pytest.fixture()
def api_client(tmp_path: Path) -> Generator[TestClient, None, None]:
    """Create a TestClient backed by an isolated SQLite DB and temp storage."""
    db_url = f"sqlite:///{tmp_path / 'api_test.db'}"
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)

    engine = create_db_engine(db_url)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )

    test_settings = Settings(
        adb_workspace_root=tmp_path,
        projects_dir="projects",
        database_url=db_url,
        paid_api_enabled=False,
        openrouter_free_only=True,
    )

    def override_get_db() -> Generator[Session, None, None]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    def override_get_storage() -> StorageService:
        return StorageService(LocalStorage(projects_dir))

    def override_get_project_service() -> Generator[ProjectService, None, None]:
        db = session_factory()
        try:
            yield ProjectService(db=db, storage=override_get_storage())
        finally:
            db.close()

    def override_get_router() -> ModelRouter:
        providers: dict[LLMProviderName, LLMProvider] = {
            LLMProviderName.OPENROUTER: OpenRouterProvider(api_key=""),
            LLMProviderName.OLLAMA: OllamaProvider(base_url="http://127.0.0.1:1"),
        }
        return ModelRouter(settings=test_settings, providers=providers)

    worker = WorkflowWorker(
        session_factory=session_factory,
        settings=test_settings,
        checkpoint_db_path=tmp_path / "api_ckpt.sqlite",
    )
    app = create_app(worker=worker)
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_project_service] = override_get_project_service
    app.dependency_overrides[get_model_router] = override_get_router

    with TestClient(app) as client:
        authenticate_client_as_admin(client, session_factory)
        yield client


def test_project_crud_specifications_and_storage(api_client: TestClient) -> None:
    """Full lifecycle: create project, list, update, specs v1/v2, storage, delete policy."""
    create_res = api_client.post(
        "/api/v1/projects",
        json={
            "name": "Legal Reasoning Dataset",
            "category": "reasoning",
            "description": "Phase 1 integration test",
        },
    )
    assert create_res.status_code == 201
    project = create_res.json()
    project_id = project["id"]
    assert project["slug"] == "legal-reasoning-dataset"
    assert project["status"] == "DRAFT"
    assert Path(project["storage_path"]).is_dir()

    list_res = api_client.get("/api/v1/projects?page=1&page_size=10")
    assert list_res.status_code == 200
    assert list_res.json()["total"] == 1

    get_res = api_client.get(f"/api/v1/projects/{project_id}")
    assert get_res.status_code == 200
    assert get_res.json()["name"] == "Legal Reasoning Dataset"

    patch_res = api_client.patch(
        f"/api/v1/projects/{project_id}",
        json={"status": "RESEARCHING"},
    )
    assert patch_res.status_code == 200
    assert patch_res.json()["status"] == "RESEARCHING"

    spec1_res = api_client.post(
        f"/api/v1/projects/{project_id}/specifications",
        json={
            "dataset_name": "LegalQA",
            "dataset_type": "qa-pairs",
            "description": "Version 1",
            "target_size": 250,
        },
    )
    assert spec1_res.status_code == 201
    assert spec1_res.json()["version"] == 1

    spec2_res = api_client.post(
        f"/api/v1/projects/{project_id}/specifications",
        json={
            "dataset_name": "LegalQA",
            "dataset_type": "qa-pairs",
            "description": "Version 2",
            "target_size": 500,
        },
    )
    assert spec2_res.status_code == 201
    assert spec2_res.json()["version"] == 2

    specs_list = api_client.get(f"/api/v1/projects/{project_id}/specifications")
    assert specs_list.status_code == 200
    assert [s["version"] for s in specs_list.json()] == [2, 1]

    spec_get = api_client.get(
        f"/api/v1/projects/{project_id}/specifications/{spec1_res.json()['id']}"
    )
    assert spec_get.status_code == 200
    assert spec_get.json()["version"] == 1

    storage_res = api_client.get(f"/api/v1/projects/{project_id}/storage")
    assert storage_res.status_code == 200
    assert storage_res.json()["usage"]["exists"] is True
    assert storage_res.json()["usage"]["directory_count"] >= 14

    # Deleting without confirm or archive is blocked
    blocked_del = api_client.delete(f"/api/v1/projects/{project_id}")
    assert blocked_del.status_code == 400

    # Archiving succeeds
    archive_del = api_client.delete(f"/api/v1/projects/{project_id}?archive=true")
    assert archive_del.status_code == 200
    assert archive_del.json()["action"] == "archived"
    assert api_client.get(f"/api/v1/projects/{project_id}").status_code == 404


def test_missing_and_invalid_resources(api_client: TestClient) -> None:
    """Missing UUIDs return 404 and invalid payloads return 422."""
    missing_id = str(uuid.uuid4())
    assert api_client.get(f"/api/v1/projects/{missing_id}").status_code == 404
    assert api_client.get("/api/v1/projects/not-a-uuid").status_code == 422
    assert (
        api_client.post("/api/v1/projects", json={"name": "", "category": "qa"}).status_code == 422
    )


def test_llm_and_system_health_endpoints(api_client: TestClient) -> None:
    """LLM provider/health/models and system health endpoints return structured responses."""
    sys_res = api_client.get("/api/v1/system/health")
    assert sys_res.status_code == 200
    assert sys_res.json()["database_ok"] is True

    providers_res = api_client.get("/api/v1/llm/providers")
    assert providers_res.status_code == 200
    assert len(providers_res.json()["providers"]) == 2

    health_res = api_client.post("/api/v1/llm/health")
    assert health_res.status_code == 200
    assert len(health_res.json()["providers"]) == 2

    models_res = api_client.get("/api/v1/llm/models")
    assert models_res.status_code == 200
    assert "models" in models_res.json()


def test_project_deletion_db_failure_restores_workspace(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """If DB commit fails during delete/archive, workspace and DB record remain intact."""
    from sqlalchemy.exc import OperationalError

    from app.api.schemas import ProjectCreateRequest

    db_url = f"sqlite:///{tmp_path / 'tx_test.db'}"
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(db_url)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )

    storage = StorageService(LocalStorage(projects_dir))
    with session_factory() as db:
        service = ProjectService(db=db, storage=storage)
        created = service.create_project(
            ProjectCreateRequest(name="Tx Safe Project", category="qa")
        )
        storage.save_file(created.slug, "00_requirements/keep.txt", "important data")

        def fail_commit() -> None:
            raise OperationalError("COMMIT", {}, Exception("simulated disk full"))

        monkeypatch.setattr(db, "commit", fail_commit)

        # Simulate DB commit failure on permanent delete (confirm=True)
        with pytest.raises(OperationalError):
            service.delete_project(created.id, confirm=True)

        # Restore real commit and verify both DB record and workspace file are intact
        monkeypatch.undo()
        persisted = service.get_project(created.id)
        assert persisted.slug == created.slug
        assert storage.read_file(created.slug, "00_requirements/keep.txt") == b"important data"

        # Simulate DB commit failure on archive=True
        monkeypatch.setattr(db, "commit", fail_commit)
        with pytest.raises(OperationalError):
            service.delete_project(created.id, archive=True)

        monkeypatch.undo()
        persisted_after_archive_fail = service.get_project(created.id)
        assert persisted_after_archive_fail.slug == created.slug
        assert storage.read_file(created.slug, "00_requirements/keep.txt") == b"important data"

        # Now real confirm=True delete succeeds and removes both DB record and workspace
        del_res = service.delete_project(created.id, confirm=True)
        assert del_res.action == "deleted"
        assert not (projects_dir / created.slug).exists()
