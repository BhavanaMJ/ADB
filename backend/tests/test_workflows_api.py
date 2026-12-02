"""API tests for agents, templates, schemas, and workflow lifecycle endpoints."""

import uuid
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

from app.api.projects import get_project_service
from app.api.workflows import get_workflow_service
from app.core.config import Settings, get_settings
from app.database.base import Base
from app.database.session import create_db_engine, get_db
from app.main import create_app
from app.services.project_service import ProjectService
from app.services.workflow_service import WorkflowService
from app.storage.local_storage import LocalStorage
from app.storage.storage_service import StorageService
from worker import WorkflowWorker


@pytest.fixture()
def workflow_api_client(tmp_path: Path) -> Generator[TestClient, None, None]:
    """Create TestClient with isolated DB, temp storage, and non-executing test worker."""
    db_url = f"sqlite:///{tmp_path / 'wf_api.db'}"
    projects_dir = tmp_path / "projects"
    projects_dir.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(db_url)
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(
        bind=engine, autoflush=False, autocommit=False, expire_on_commit=False
    )

    base_settings = Settings()
    test_settings = Settings(
        adb_workspace_root=base_settings.adb_workspace_root,
        projects_dir=str(projects_dir),
        database_url=db_url,
    )
    worker = WorkflowWorker(session_factory=session_factory, settings=test_settings)

    def override_get_db() -> Generator[Session, None, None]:
        db = session_factory()
        try:
            yield db
        finally:
            db.close()

    def override_get_project_service() -> Generator[ProjectService, None, None]:
        db = session_factory()
        try:
            yield ProjectService(db=db, storage=StorageService(LocalStorage(projects_dir)))
        finally:
            db.close()

    def override_get_workflow_service() -> Generator[WorkflowService, None, None]:
        db = session_factory()
        try:
            yield WorkflowService(db=db, worker=worker)
        finally:
            db.close()

    app = create_app()
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_project_service] = override_get_project_service
    app.dependency_overrides[get_workflow_service] = override_get_workflow_service

    with TestClient(app) as client:
        yield client


def test_registry_endpoints(workflow_api_client: TestClient) -> None:
    """GET /agents, /templates, and /schemas return registered Phase 2 metadata."""
    agents_res = workflow_api_client.get("/api/v1/agents")
    assert agents_res.status_code == 200
    names = [a["agent_name"] for a in agents_res.json()]
    assert names == [
        "planner",
        "researcher",
        "synthesizer",
        "curator",
        "validator",
        "reviewer",
        "benchmarker",
        "exporter",
    ]

    templates_res = workflow_api_client.get("/api/v1/templates")
    assert templates_res.status_code == 200
    assert len(templates_res.json()) >= 3

    schemas_res = workflow_api_client.get("/api/v1/schemas")
    assert schemas_res.status_code == 200
    assert len(schemas_res.json()) >= 3


def test_workflow_lifecycle_endpoints(workflow_api_client: TestClient) -> None:
    """Start, duplicate prevention, detail retrieval, cancellation, and invalid transitions."""
    proj = workflow_api_client.post(
        "/api/v1/projects",
        json={"name": "WF API Project", "category": "qa"},
    ).json()
    spec = workflow_api_client.post(
        f"/api/v1/projects/{proj['id']}/specifications",
        json={
            "dataset_name": "APIQA",
            "dataset_type": "qa-pairs",
            "description": "API test",
            "target_size": 10,
        },
    ).json()

    start_res = workflow_api_client.post(
        f"/api/v1/projects/{proj['id']}/workflows",
        json={"specification_id": spec["id"]},
    )
    assert start_res.status_code == 202
    wf_id = start_res.json()["id"]
    assert start_res.json()["status"] == "pending"

    # Duplicate active workflow rejected with 409
    dup_res = workflow_api_client.post(
        f"/api/v1/projects/{proj['id']}/workflows",
        json={"specification_id": spec["id"]},
    )
    assert dup_res.status_code == 409

    list_res = workflow_api_client.get(f"/api/v1/projects/{proj['id']}/workflows")
    assert list_res.status_code == 200
    assert len(list_res.json()) == 1

    detail_res = workflow_api_client.get(f"/api/v1/workflows/{wf_id}")
    assert detail_res.status_code == 200
    assert len(detail_res.json()["events"]) >= 1

    agents_res = workflow_api_client.get(f"/api/v1/workflows/{wf_id}/agents")
    assert agents_res.status_code == 200

    # Decision while not waiting_for_input -> 409
    bad_decision = workflow_api_client.post(
        f"/api/v1/workflows/{wf_id}/decision",
        json={"decision": {"note": "test"}},
    )
    assert bad_decision.status_code == 409

    # Cancel pending workflow -> 200 cancelled
    cancel_res = workflow_api_client.post(f"/api/v1/workflows/{wf_id}/cancel")
    assert cancel_res.status_code == 200
    assert cancel_res.json()["status"] == "cancelled"

    # Cancel again in terminal state -> 409
    cancel_again = workflow_api_client.post(f"/api/v1/workflows/{wf_id}/cancel")
    assert cancel_again.status_code == 409

    # Missing resources -> 404
    missing_id = str(uuid.uuid4())
    assert workflow_api_client.get(f"/api/v1/workflows/{missing_id}").status_code == 404
    assert (
        workflow_api_client.post(
            f"/api/v1/projects/{proj['id']}/workflows",
            json={"specification_id": missing_id},
        ).status_code
        == 404
    )
