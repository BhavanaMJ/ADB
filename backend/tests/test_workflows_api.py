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
from tests.auth_helpers import authenticate_client_as_admin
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
    worker = WorkflowWorker(
        session_factory=session_factory,
        settings=test_settings,
        checkpoint_db_path=tmp_path / "wf_api_ckpt.sqlite",
        enable_polling=False,
    )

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

    app = create_app(worker=worker)
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_project_service] = override_get_project_service
    app.dependency_overrides[get_workflow_service] = override_get_workflow_service

    with TestClient(app) as client:
        authenticate_client_as_admin(client, session_factory)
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


async def test_clarification_decision_and_resume_lifecycle(tmp_path: Path) -> None:
    """Full pause -> persist clarification -> invalid/valid decision -> resume -> preserve state."""
    import json

    import httpx

    from app.llm import LLMProviderName, ModelRouter, OllamaProvider, TaskRoutingRule, TaskType

    db_url = f"sqlite:///{tmp_path / 'clarify_api.db'}"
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
        default_local_model="llama3.1:8b",
    )

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        sys_msg = body["messages"][0]["content"]
        if "Planner" in sys_msg:
            content = json.dumps(
                {
                    "needs_clarification": False,
                    "recommended_schema_id": "qa-pairs",
                    "recommended_template_id": "qa-pairs",
                }
            )
        elif "Researcher" in sys_msg:
            content = json.dumps({"sources": [], "gaps": []})
        elif "Synthesizer" in sys_msg:
            content = json.dumps(
                {
                    "records": [
                        {
                            "question": "What is ADB?",
                            "answer": "Autonomous Dataset Builder.",
                            "category": "general",
                        }
                    ]
                }
            )
        else:
            content = json.dumps(
                {"review_status": "passed", "findings": [], "licensing_concerns": []}
            )
        return httpx.Response(
            200,
            json={
                "model": "llama3.1:8b",
                "message": {"content": content},
                "prompt_eval_count": 5,
                "eval_count": 5,
            },
        )

    def make_router() -> ModelRouter:
        ollama = OllamaProvider(
            default_model="llama3.1:8b",
            client=httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        )
        router = ModelRouter(
            settings=test_settings,
            providers={LLMProviderName.OLLAMA: ollama},
        )
        for t in (TaskType.RESEARCH, TaskType.GENERATION, TaskType.CONTENT_REVIEW):
            router.registry.set_routing_rule(
                TaskRoutingRule(
                    task_type=t,
                    preferred_provider=LLMProviderName.OLLAMA,
                    preferred_model="llama3.1:8b",
                    fallback_provider=None,
                )
            )
        return router

    worker = WorkflowWorker(
        session_factory=session_factory,
        settings=test_settings,
        model_router_factory=make_router,
        checkpoint_db_path=tmp_path / "clarify_ckpt.sqlite",
        enable_polling=False,
    )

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

    app = create_app(worker=worker)
    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_project_service] = override_get_project_service
    app.dependency_overrides[get_workflow_service] = override_get_workflow_service

    with TestClient(app) as client:
        authenticate_client_as_admin(client, session_factory)
        proj = client.post(
            "/api/v1/projects",
            json={"name": "Clarify Proj", "category": "qa"},
        ).json()
        # Missing target_size triggers waiting_for_input at planner
        spec = client.post(
            f"/api/v1/projects/{proj['id']}/specifications",
            json={
                "dataset_name": "ClarifyQA",
                "dataset_type": "qa-pairs",
                "description": "Needs target_size clarification",
            },
        ).json()

        wf_id = client.post(
            f"/api/v1/projects/{proj['id']}/workflows",
            json={"specification_id": spec["id"]},
        ).json()["id"]

        await worker.execute_workflow_run(uuid.UUID(wf_id))

        paused = client.get(f"/api/v1/workflows/{wf_id}").json()
        assert paused["status"] == "waiting_for_input"
        assert paused["clarification_request"]["stage"] == "planner"

        # Invalid empty decision -> 409
        assert (
            client.post(
                f"/api/v1/workflows/{wf_id}/decision",
                json={"decision": {}},
            ).status_code
            == 409
        )

        # Invalid resume stage -> 409
        assert (
            client.post(
                f"/api/v1/workflows/{wf_id}/decision",
                json={"decision": {"target_size": 5}, "resume_from_stage": "bogus"},
            ).status_code
            == 409
        )

        # Valid decision re-enqueues workflow as pending
        resumed = client.post(
            f"/api/v1/workflows/{wf_id}/decision",
            json={"decision": {"target_size": 5}, "resume_from_stage": "planner"},
        )
        assert resumed.status_code == 200
        assert resumed.json()["status"] == "pending"

        await worker.execute_workflow_run(uuid.UUID(wf_id))

        completed = client.get(f"/api/v1/workflows/{wf_id}").json()
        assert completed["status"] in ("completed", "completed_with_warnings")
        assert completed["output_summary"]["curated_count"] == 1
        assert completed["output_summary"]["export_result"]["handoff_ready"] is True

        # Cancelled workflow cannot be resumed
        wf2_id = client.post(
            f"/api/v1/projects/{proj['id']}/workflows",
            json={"specification_id": spec["id"]},
        ).json()["id"]
        assert client.post(f"/api/v1/workflows/{wf2_id}/cancel").status_code == 200
        assert (
            client.post(
                f"/api/v1/workflows/{wf2_id}/decision",
                json={"decision": {"target_size": 5}},
            ).status_code
            == 409
        )
