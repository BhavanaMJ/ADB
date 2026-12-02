"""Phase 0 health and configuration tests."""

from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import app


def test_health_endpoint() -> None:
    """GET /health should return 200 OK with expected schema."""
    client = TestClient(app)
    response = client.get("/health")
    assert response.status_code == 200
    data = response.json()
    assert data["status"] == "ok"
    assert data["version"] == "0.1.0"
    assert "timestamp" in data


def test_v1_health_endpoint() -> None:
    """GET /api/v1/health should also return 200 OK."""
    client = TestClient(app)
    response = client.get("/api/v1/health")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_settings_cors_parsing() -> None:
    """CORS origins string should split into a clean list."""
    settings = Settings(cors_origins="http://localhost:5173, http://127.0.0.1:5173 ")
    assert settings.cors_origin_list == [
        "http://localhost:5173",
        "http://127.0.0.1:5173",
    ]
