"""Pydantic request and response schemas for Project, Specification, and LLM APIs."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.database.models.project import ProjectStatus
from app.llm.schemas import ModelInfo, ProviderHealth
from app.storage.base import FileMetadata, StorageUsage


class ProjectCreateRequest(BaseModel):
    """Payload to create a new dataset project."""

    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    category: str = Field(min_length=1, max_length=100)


class ProjectUpdateRequest(BaseModel):
    """Payload to update mutable project fields."""

    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    category: str | None = Field(default=None, min_length=1, max_length=100)
    status: ProjectStatus | None = None


class ProjectResponse(BaseModel):
    """Serialized Project representation."""

    id: uuid.UUID
    name: str
    slug: str
    description: str | None
    category: str
    status: ProjectStatus
    storage_path: str
    created_at: datetime
    updated_at: datetime


class PaginatedProjectsResponse(BaseModel):
    """Paginated list of projects."""

    items: list[ProjectResponse]
    total: int = Field(ge=0)
    page: int = Field(ge=1)
    page_size: int = Field(ge=1)


class ProjectDeleteResponse(BaseModel):
    """Response returned when deleting or archiving a project."""

    project_id: uuid.UUID
    action: str
    archived_path: str | None = None
    message: str


class DatasetSpecCreateRequest(BaseModel):
    """Payload to create a new dataset specification version."""

    dataset_name: str = Field(min_length=1, max_length=200)
    dataset_type: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=10000)
    target_size: int | None = Field(default=None, ge=1)
    schema_definition: dict[str, Any] = Field(default_factory=dict)
    taxonomy: dict[str, Any] = Field(default_factory=dict)
    language_requirements: dict[str, Any] = Field(default_factory=dict)
    quality_requirements: dict[str, Any] = Field(default_factory=dict)
    generation_configuration: dict[str, Any] = Field(default_factory=dict)
    acceptance_criteria: dict[str, Any] = Field(default_factory=dict)


class DatasetSpecResponse(BaseModel):
    """Serialized DatasetSpecification representation."""

    id: uuid.UUID
    project_id: uuid.UUID
    version: int
    dataset_name: str
    dataset_type: str
    description: str
    target_size: int | None
    schema_definition: dict[str, Any]
    taxonomy: dict[str, Any]
    language_requirements: dict[str, Any]
    quality_requirements: dict[str, Any]
    generation_configuration: dict[str, Any]
    acceptance_criteria: dict[str, Any]
    created_at: datetime
    updated_at: datetime


class ProjectStorageResponse(BaseModel):
    """Storage usage and file listing for a project workspace."""

    usage: StorageUsage
    files: list[FileMetadata]


class LLMHealthCheckResponse(BaseModel):
    """Aggregated provider health check results."""

    providers: list[ProviderHealth]


class LLMProviderSummary(BaseModel):
    """Summary of configured LLM provider settings (without secrets)."""

    provider: str
    configured: bool
    base_url: str
    default_model: str
    paid_api_enabled: bool
    free_only: bool


class LLMProvidersResponse(BaseModel):
    """List of configured LLM providers."""

    providers: list[LLMProviderSummary]


class LLMModelsResponse(BaseModel):
    """List of available models across configured providers."""

    models: list[ModelInfo]


class SystemHealthResponse(BaseModel):
    """Full system health status including database and storage."""

    status: str
    service: str
    version: str
    environment: str
    database_ok: bool
    storage_ok: bool
    timestamp: datetime
