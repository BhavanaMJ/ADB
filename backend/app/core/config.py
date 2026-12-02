"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# Resolve repository/workspace root from backend/app/core/config.py -> ADB/
DEFAULT_WORKSPACE_ROOT = Path(__file__).resolve().parents[3]


class Settings(BaseSettings):
    """Runtime configuration for the ADB backend."""

    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = Field(default="ADB (Autonomous Dataset Builder)")
    app_version: str = Field(default="0.1.0")
    app_env: Literal["development", "test", "production"] = Field(default="development")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = Field(default="INFO")
    log_format: Literal["json", "text"] = Field(default="json")

    backend_host: str = Field(default="127.0.0.1")
    backend_port: int = Field(default=8000, ge=1, le=65535)
    cors_origins: str = Field(default="http://localhost:5173,http://127.0.0.1:5173")

    # Workspace & Storage
    adb_workspace_root: Path = Field(default=DEFAULT_WORKSPACE_ROOT)
    projects_dir: str = Field(default="projects")
    prompts_dir: str = Field(default="prompts")
    schemas_dir: str = Field(default="schemas")
    dataset_templates_dir: str = Field(default="dataset_templates")

    # Database
    database_url: str = Field(default="")

    # LLM Gateway & Cost Controls
    paid_api_enabled: bool = Field(default=False)
    openrouter_free_only: bool = Field(default=True)
    monthly_api_budget: float = Field(default=0.0, ge=0.0)
    project_api_budget: float = Field(default=0.0, ge=0.0)

    openrouter_api_key: str = Field(default="")
    openrouter_base_url: str = Field(default="https://openrouter.ai/api/v1")
    default_cloud_model: str = Field(default="")

    ollama_base_url: str = Field(default="http://localhost:11434")
    default_local_model: str = Field(default="")

    llm_request_timeout: float = Field(default=30.0, gt=0.0)
    llm_max_retries: int = Field(default=2, ge=0, le=5)

    # Phase 3: Validation, Deduplication, Benchmarking & Export
    deduplication_enabled: bool = Field(default=True)
    near_duplicate_enabled: bool = Field(default=False)
    near_duplicate_threshold: float = Field(default=0.85, ge=0.0, le=1.0)
    default_train_ratio: float = Field(default=0.8, gt=0.0, lt=1.0)
    default_val_ratio: float = Field(default=0.1, ge=0.0, lt=1.0)
    default_test_ratio: float = Field(default=0.1, ge=0.0, lt=1.0)
    default_random_seed: int = Field(default=42, ge=0)
    max_export_size_bytes: int = Field(default=100 * 1024 * 1024, gt=0)
    max_review_package_size_bytes: int = Field(default=100 * 1024 * 1024, gt=0)

    @property
    def cors_origin_list(self) -> list[str]:
        """Return parsed list of allowed CORS origins."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def resolved_projects_dir(self) -> Path:
        """Resolve projects storage directory relative to the configured ADB workspace."""
        return self._resolve_workspace_path(self.projects_dir)

    @property
    def resolved_prompts_dir(self) -> Path:
        """Resolve prompts directory relative to the configured ADB workspace."""
        return self._resolve_workspace_path(self.prompts_dir)

    @property
    def resolved_schemas_dir(self) -> Path:
        """Resolve schemas directory relative to the configured ADB workspace."""
        return self._resolve_workspace_path(self.schemas_dir)

    @property
    def resolved_templates_dir(self) -> Path:
        """Resolve dataset templates directory relative to the configured ADB workspace."""
        return self._resolve_workspace_path(self.dataset_templates_dir)

    def _resolve_workspace_path(self, raw_path: str) -> Path:
        candidate = Path(raw_path)
        if candidate.is_absolute():
            return candidate.resolve()
        return (self.adb_workspace_root.resolve() / candidate).resolve()

    @property
    def resolved_database_url(self) -> str:
        """Return configured database URL or default SQLite path inside projects/."""
        if self.database_url:
            return self.database_url
        db_path = self.resolved_projects_dir / "adb.db"
        return f"sqlite:///{db_path}"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
