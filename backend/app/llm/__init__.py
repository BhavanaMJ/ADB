"""Provider-independent LLM gateway package."""

from functools import lru_cache

from app.core.config import get_settings
from app.llm.base import LLMProvider
from app.llm.exceptions import (
    AllProvidersFailedError,
    BudgetExceededError,
    LLMError,
    ModelNotConfiguredError,
    PaidModelRestrictedError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RateLimitError,
    StructuredOutputError,
)
from app.llm.model_registry import ModelRegistry, TaskRoutingRule
from app.llm.providers import OllamaProvider, OpenRouterProvider
from app.llm.router import ModelRouter
from app.llm.schemas import (
    LLMMessage,
    LLMProviderName,
    LLMRequest,
    LLMResponse,
    ModelInfo,
    ProviderHealth,
    TaskType,
    TokenUsage,
    UsageRecord,
)
from app.llm.usage_tracker import UsageTracker


@lru_cache(maxsize=1)
def get_model_router() -> ModelRouter:
    """Build and cache the application ModelRouter from settings."""
    settings = get_settings()
    providers: dict[LLMProviderName, LLMProvider] = {
        LLMProviderName.OPENROUTER: OpenRouterProvider(
            api_key=settings.openrouter_api_key,
            base_url=settings.openrouter_base_url,
            default_model=settings.default_cloud_model,
            timeout=settings.llm_request_timeout,
            max_retries=settings.llm_max_retries,
        ),
        LLMProviderName.OLLAMA: OllamaProvider(
            base_url=settings.ollama_base_url,
            default_model=settings.default_local_model,
            timeout=settings.llm_request_timeout,
        ),
    }
    return ModelRouter(settings=settings, providers=providers)


__all__ = [
    "AllProvidersFailedError",
    "BudgetExceededError",
    "LLMError",
    "LLMMessage",
    "LLMProvider",
    "LLMProviderName",
    "LLMRequest",
    "LLMResponse",
    "ModelInfo",
    "ModelNotConfiguredError",
    "ModelRegistry",
    "ModelRouter",
    "OllamaProvider",
    "OpenRouterProvider",
    "PaidModelRestrictedError",
    "ProviderHealth",
    "ProviderTimeoutError",
    "ProviderUnavailableError",
    "RateLimitError",
    "StructuredOutputError",
    "TaskRoutingRule",
    "TaskType",
    "TokenUsage",
    "UsageRecord",
    "UsageTracker",
    "get_model_router",
]
