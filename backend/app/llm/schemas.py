"""Pydantic schemas and enums for the provider-independent LLM gateway."""

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field


class LLMProviderName(str, Enum):
    """Supported LLM providers."""

    OPENROUTER = "OPENROUTER"
    OLLAMA = "OLLAMA"


class TaskType(str, Enum):
    """Task categories for centralized model routing."""

    RESEARCH = "RESEARCH"
    GENERATION = "GENERATION"
    CONTENT_REVIEW = "CONTENT_REVIEW"
    STRUCTURAL_VALIDATION = "STRUCTURAL_VALIDATION"
    BENCHMARKING = "BENCHMARKING"


class LLMMessage(BaseModel):
    """Single chat message."""

    role: Literal["system", "user", "assistant"]
    content: str


class LLMRequest(BaseModel):
    """Normalized request contract passed to any LLM provider or router."""

    system_message: str | None = None
    user_message: str
    model: str | None = None
    temperature: float = Field(default=0.2, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, ge=1)
    timeout: float | None = Field(default=None, gt=0.0)
    structured_schema: dict[str, Any] | None = None
    task_type: TaskType = TaskType.GENERATION
    allow_paid: bool = False
    project_id: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)

    def to_messages(self) -> list[LLMMessage]:
        """Build ordered chat messages from system and user prompts."""
        messages: list[LLMMessage] = []
        if self.system_message:
            messages.append(LLMMessage(role="system", content=self.system_message))
        messages.append(LLMMessage(role="user", content=self.user_message))
        return messages


class TokenUsage(BaseModel):
    """Normalized token usage counters."""

    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)


class LLMResponse(BaseModel):
    """Normalized response returned by any LLM provider."""

    provider: LLMProviderName
    model: str
    content: str
    parsed_json: dict[str, Any] | None = None
    usage: TokenUsage = Field(default_factory=TokenUsage)
    duration_ms: float = Field(ge=0.0)
    estimated_cost: float | None = None
    request_metadata: dict[str, Any] = Field(default_factory=dict)


class ProviderHealth(BaseModel):
    """Health status for an LLM provider."""

    provider: LLMProviderName
    available: bool
    status: Literal["healthy", "degraded", "unavailable", "unconfigured"]
    latency_ms: float | None = None
    message: str
    checked_at: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))


class ModelInfo(BaseModel):
    """Normalized model metadata exposed by a provider."""

    provider: LLMProviderName
    model_id: str
    display_name: str
    is_free: bool = False
    supports_structured_output: bool = False
    context_length: int | None = None
    pricing_per_million_input: float | None = None
    pricing_per_million_output: float | None = None


class UsageRecord(BaseModel):
    """Audit record for an LLM request attempt."""

    timestamp: datetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    provider: LLMProviderName
    model: str
    task: TaskType
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    duration_ms: float = Field(default=0.0, ge=0.0)
    status: Literal["success", "failed", "blocked"]
    is_paid: bool = False
    estimated_cost: float | None = None
    project_id: str | None = None
    error_message: str | None = None
    request_metadata: dict[str, Any] = Field(default_factory=dict)
