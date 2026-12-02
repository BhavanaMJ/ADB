"""Abstract provider contract for the LLM gateway."""

from abc import ABC, abstractmethod

from app.llm.schemas import (
    LLMProviderName,
    LLMRequest,
    LLMResponse,
    ModelInfo,
    ProviderHealth,
)


class LLMProvider(ABC):
    """Abstract base class implemented by all LLM providers."""

    provider_name: LLMProviderName

    @abstractmethod
    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Generate a text completion for the given request."""

    @abstractmethod
    async def generate_structured(self, request: LLMRequest) -> LLMResponse:
        """Generate and validate a structured JSON completion."""

    @abstractmethod
    async def health_check(self) -> ProviderHealth:
        """Check whether the provider endpoint is reachable and ready."""

    @abstractmethod
    async def get_available_models(self) -> list[ModelInfo]:
        """Return models currently available from this provider."""
