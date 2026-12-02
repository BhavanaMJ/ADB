"""Configurable model registry and task-to-provider routing rules."""

from pydantic import BaseModel

from app.core.config import Settings
from app.llm.schemas import LLMProviderName, ModelInfo, TaskType


class TaskRoutingRule(BaseModel):
    """Defines preferred and fallback providers/models for a task type."""

    task_type: TaskType
    llm_enabled: bool = True
    preferred_provider: LLMProviderName | None = None
    fallback_provider: LLMProviderName | None = None
    preferred_model: str = ""
    fallback_model: str = ""


class ModelRegistry:
    """Central registry of configured models and task routing rules."""

    def __init__(self, settings: Settings) -> None:
        self._models: dict[tuple[LLMProviderName, str], ModelInfo] = {}
        self._rules: dict[TaskType, TaskRoutingRule] = {
            TaskType.RESEARCH: TaskRoutingRule(
                task_type=TaskType.RESEARCH,
                llm_enabled=True,
                preferred_provider=LLMProviderName.OPENROUTER,
                fallback_provider=LLMProviderName.OLLAMA,
                preferred_model=settings.default_cloud_model,
                fallback_model=settings.default_local_model,
            ),
            TaskType.GENERATION: TaskRoutingRule(
                task_type=TaskType.GENERATION,
                llm_enabled=True,
                preferred_provider=LLMProviderName.OPENROUTER,
                fallback_provider=LLMProviderName.OLLAMA,
                preferred_model=settings.default_cloud_model,
                fallback_model=settings.default_local_model,
            ),
            TaskType.CONTENT_REVIEW: TaskRoutingRule(
                task_type=TaskType.CONTENT_REVIEW,
                llm_enabled=True,
                preferred_provider=LLMProviderName.OPENROUTER,
                fallback_provider=LLMProviderName.OLLAMA,
                preferred_model=settings.default_cloud_model,
                fallback_model=settings.default_local_model,
            ),
            TaskType.STRUCTURAL_VALIDATION: TaskRoutingRule(
                task_type=TaskType.STRUCTURAL_VALIDATION,
                llm_enabled=False,
            ),
            TaskType.BENCHMARKING: TaskRoutingRule(
                task_type=TaskType.BENCHMARKING,
                llm_enabled=False,
            ),
        }

    def register_model(self, model_info: ModelInfo) -> None:
        """Register or update model capability and pricing metadata."""
        self._models[(model_info.provider, model_info.model_id)] = model_info

    def get_model_info(self, provider: LLMProviderName, model_id: str) -> ModelInfo | None:
        """Look up registered metadata for a provider/model pair."""
        return self._models.get((provider, model_id))

    def list_registered_models(self) -> list[ModelInfo]:
        """Return all registered models."""
        return list(self._models.values())

    def set_routing_rule(self, rule: TaskRoutingRule) -> None:
        """Override routing rule for a specific task type."""
        self._rules[rule.task_type] = rule

    def get_routing_rule(self, task_type: TaskType) -> TaskRoutingRule:
        """Return the configured routing rule for a task type."""
        return self._rules[task_type]
