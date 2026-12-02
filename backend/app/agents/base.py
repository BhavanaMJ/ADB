"""Shared agent execution contract, enums, and base class for all eight ADB agents."""

import time
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, Field

from app.core.logging import get_logger
from app.llm import ModelRouter
from app.registries import PromptRegistry, SchemaRegistry, TemplateRegistry
from app.storage import StorageService

logger = get_logger(__name__)

OutputT = TypeVar("OutputT", bound=BaseModel)


class AgentName(str, Enum):
    """Canonical identifiers for the eight ADB agents."""

    PLANNER = "planner"
    RESEARCHER = "researcher"
    SYNTHESIZER = "synthesizer"
    CURATOR = "curator"
    VALIDATOR = "validator"
    REVIEWER = "reviewer"
    BENCHMARKER = "benchmarker"
    EXPORTER = "exporter"


class AgentExecutionStatus(str, Enum):
    """Normalized execution outcomes for any agent invocation."""

    SUCCESS = "success"
    PASSED_WITH_WARNINGS = "passed_with_warnings"
    NEEDS_CLARIFICATION = "needs_clarification"
    NEEDS_REVISION = "needs_revision"
    BLOCKED = "blocked"
    FAILED = "failed"
    UNSUPPORTED = "unsupported"


class AgentDescriptor(BaseModel):
    """Public metadata describing a registered agent and its capabilities."""

    agent_name: AgentName
    description: str
    uses_llm: bool
    prompt_version: str | None = None
    capabilities: list[str] = Field(default_factory=list)


class AgentExecutionContext:
    """Shared runtime dependencies injected into agents during execution."""

    def __init__(
        self,
        *,
        model_router: ModelRouter | None = None,
        prompt_registry: PromptRegistry | None = None,
        schema_registry: SchemaRegistry | None = None,
        template_registry: TemplateRegistry | None = None,
        storage_service: StorageService | None = None,
    ) -> None:
        self.model_router = model_router
        self.prompt_registry = prompt_registry
        self.schema_registry = schema_registry
        self.template_registry = template_registry
        self.storage_service = storage_service


class AgentResult(BaseModel, Generic[OutputT]):
    """Standardized agent execution result contract."""

    agent_name: AgentName
    status: AgentExecutionStatus
    input_summary: dict[str, Any] = Field(default_factory=dict)
    output: OutputT | None = None
    warnings: list[str] = Field(default_factory=list)
    errors: list[str] = Field(default_factory=list)
    started_at: datetime
    completed_at: datetime
    duration_ms: float = Field(ge=0.0)
    model_provider: str | None = None
    model_name: str | None = None
    prompt_version: str | None = None
    usage_metadata: dict[str, Any] = Field(default_factory=dict)
    retryable: bool = False


class BaseAgent(ABC, Generic[OutputT]):
    """Abstract base class enforcing consistent timing, logging, and error handling."""

    agent_name: AgentName
    description: str
    uses_llm: bool = False
    prompt_version: str | None = None
    capabilities: list[str] = []

    def descriptor(self) -> AgentDescriptor:
        """Return public metadata describing this agent."""
        return AgentDescriptor(
            agent_name=self.agent_name,
            description=self.description,
            uses_llm=self.uses_llm,
            prompt_version=self.prompt_version,
            capabilities=list(self.capabilities),
        )

    @abstractmethod
    async def execute(
        self,
        agent_input: BaseModel,
        context: AgentExecutionContext,
    ) -> AgentResult[OutputT]:
        """Execute agent logic and return a typed AgentResult."""

    async def run(
        self,
        agent_input: BaseModel,
        context: AgentExecutionContext,
    ) -> AgentResult[OutputT]:
        """Run the agent with standardized timing, exception handling, and validation."""
        started_at = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        logger.info("Starting agent=%s", self.agent_name.value)
        try:
            result = await self.execute(agent_input, context)
            if result.status == AgentExecutionStatus.SUCCESS and result.output is None:
                return AgentResult[OutputT](
                    agent_name=self.agent_name,
                    status=AgentExecutionStatus.FAILED,
                    input_summary=result.input_summary,
                    output=None,
                    warnings=result.warnings,
                    errors=["Agent reported success without required output"],
                    started_at=started_at,
                    completed_at=datetime.now(timezone.utc),
                    duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    prompt_version=self.prompt_version,
                )
            return result
        except Exception as exc:
            completed_at = datetime.now(timezone.utc)
            logger.exception("Agent failed agent=%s error=%s", self.agent_name.value, str(exc))
            return AgentResult[OutputT](
                agent_name=self.agent_name,
                status=AgentExecutionStatus.FAILED,
                input_summary={"input_type": type(agent_input).__name__},
                output=None,
                errors=[str(exc)],
                started_at=started_at,
                completed_at=completed_at,
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                prompt_version=self.prompt_version,
            )
