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
    database_provider: Literal["sqlite", "postgresql"] = Field(default="sqlite")
    database_url: str = Field(default="")
    database_pool_size: int = Field(default=10, ge=1, le=100)
    database_max_overflow: int = Field(default=20, ge=0, le=100)
    database_pool_timeout: float = Field(default=30.0, gt=0.0)
    database_pool_recycle: int = Field(default=1800, ge=60)
    checkpoint_provider: Literal["sqlite", "postgresql"] = Field(default="sqlite")

    # Object Storage (optional S3 / MinIO)
    storage_provider: Literal["local", "s3"] = Field(default="local")
    s3_bucket: str = Field(default="")
    s3_endpoint_url: str = Field(default="")
    s3_region: str = Field(default="us-east-1")
    s3_prefix: str = Field(default="adb")
    s3_use_ssl: bool = Field(default=True)
    s3_verify_ssl: bool = Field(default=True)

    # Observability & Rate Limiting
    metrics_enabled: bool = Field(default=True)
    multi_instance_mode: bool = Field(default=False)
    trusted_proxy_hosts: str = Field(default="")
    rate_limit_enabled: bool = Field(default=True)
    rate_limit_backend: Literal["memory", "redis"] = Field(default="memory")
    rate_limit_default_requests: int = Field(default=120, ge=1)
    rate_limit_window_seconds: int = Field(default=60, ge=1)
    rate_limit_llm_requests: int = Field(default=30, ge=1)
    rate_limit_workflow_requests: int = Field(default=20, ge=1)
    rate_limit_artifact_requests: int = Field(default=60, ge=1)
    redis_url: str = Field(default="")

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

    # Phase 5: Data Acquisition & Provenance
    acquisition_max_search_results: int = Field(default=50, ge=1, le=200)
    acquisition_max_selected_items: int = Field(default=25, ge=1, le=100)
    acquisition_max_item_bytes: int = Field(default=25 * 1024 * 1024, gt=0)
    acquisition_max_total_bytes: int = Field(default=100 * 1024 * 1024, gt=0)
    acquisition_connect_timeout: float = Field(default=5.0, gt=0.0)
    acquisition_read_timeout: float = Field(default=15.0, gt=0.0)
    acquisition_total_timeout: float = Field(default=30.0, gt=0.0)
    acquisition_max_redirects: int = Field(default=3, ge=0, le=5)
    acquisition_provider_rate_limit_rpm: int = Field(default=30, ge=1)
    acquisition_import_max_bytes: int = Field(default=25 * 1024 * 1024, gt=0)
    acquisition_import_max_rows: int = Field(default=50000, ge=1)
    openverse_api_key: str = Field(default="")
    wikimedia_user_agent: str = Field(
        default="ADB-DatasetBuilder/0.1 (local-first; contact=ops@example.invalid)"
    )

    # Phase 7: Authentication, Sessions, CSRF & Bootstrap
    auth_session_ttl_seconds: int = Field(default=86400, ge=300, le=2592000)
    auth_cookie_name: str = Field(default="adb_session")
    auth_csrf_cookie_name: str = Field(default="adb_csrf")
    auth_cookie_secure: bool = Field(default=False)
    auth_cookie_samesite: Literal["lax", "strict", "none"] = Field(default="lax")
    auth_login_rate_limit_requests: int = Field(default=10, ge=1)
    auth_login_rate_limit_window_seconds: int = Field(default=60, ge=1)
    auth_bootstrap_enabled: bool = Field(default=False)
    auth_bootstrap_admin_username: str = Field(default="")
    auth_bootstrap_admin_email: str = Field(default="")
    auth_bootstrap_admin_password: str = Field(default="")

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
        if self.database_provider == "postgresql":
            raise ValueError(
                "DATABASE_URL must be configured when database_provider='postgresql'."
            )
        db_path = self.resolved_projects_dir / "adb.db"
        return f"sqlite:///{db_path}"

    def validate_runtime_configuration(self) -> None:
        """Fail closed on unsafe or unsupported provider/security combinations."""
        if self.app_env == "production" and "*" in self.cors_origin_list:
            raise ValueError(
                "Wildcard CORS origins ('*') are forbidden in production when "
                "credentials are enabled."
            )
        if self.auth_cookie_samesite == "none" and not self.auth_cookie_secure:
            raise ValueError(
                "auth_cookie_samesite='none' requires auth_cookie_secure=True."
            )
        if self.app_env == "production" and not self.auth_cookie_secure:
            raise ValueError(
                "auth_cookie_secure must be True when app_env='production'."
            )
        if self.auth_bootstrap_enabled and (
            not self.auth_bootstrap_admin_username.strip()
            or not self.auth_bootstrap_admin_email.strip()
            or not self.auth_bootstrap_admin_password
        ):
            raise ValueError(
                "auth_bootstrap_enabled=True requires auth_bootstrap_admin_username, "
                "auth_bootstrap_admin_email, and auth_bootstrap_admin_password."
            )

        if self.database_provider == "postgresql":
            if not self.database_url or not (
                self.database_url.startswith("postgresql://")
                or self.database_url.startswith("postgresql+psycopg://")
            ):
                raise ValueError(
                    "database_provider='postgresql' requires a valid 'postgresql://' or "
                    "'postgresql+psycopg://' DATABASE_URL."
                )
        elif self.database_url and not self.database_url.startswith("sqlite:"):
            raise ValueError(
                "database_provider='sqlite' cannot be paired with a non-SQLite DATABASE_URL."
            )

        if self.checkpoint_provider == "postgresql":
            raise ValueError(
                "checkpoint_provider='postgresql' is not supported in Phase 4 because "
                "LangGraph atomic checkpoint fencing requires SQLite BEGIN IMMEDIATE parity."
            )

        if (
            self.database_provider == "postgresql"
            and self.checkpoint_provider == "sqlite"
            and (self.app_env == "production" or self.multi_instance_mode)
        ):
            raise ValueError(
                "Unsupported production configuration: database_provider='postgresql' cannot "
                "silently use local SQLite checkpoints in production or multi-instance mode."
            )

        if self.storage_provider == "s3":
            if not self.s3_bucket.strip():
                raise ValueError("s3_bucket is required when storage_provider='s3'.")
            if self.s3_endpoint_url and not (
                self.s3_endpoint_url.startswith("http://")
                or self.s3_endpoint_url.startswith("https://")
            ):
                raise ValueError("s3_endpoint_url must start with 'http://' or 'https://'.")

        if self.rate_limit_enabled:
            if self.rate_limit_backend == "redis" and not self.redis_url.strip():
                raise ValueError("redis_url is required when rate_limit_backend='redis'.")
            if self.multi_instance_mode and self.rate_limit_backend == "memory":
                raise ValueError(
                    "In-memory rate limiting is not safe when multi_instance_mode=True; "
                    "configure rate_limit_backend='redis' with redis_url."
                )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
