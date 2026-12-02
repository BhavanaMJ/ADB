"""Typed exceptions for the LLM gateway subsystem."""

from typing import Any


class LLMError(Exception):
    """Base exception for all LLM gateway errors."""

    def __init__(
        self,
        message: str,
        *,
        provider: str | None = None,
        model: str | None = None,
        request_metadata: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.model = model
        self.request_metadata = request_metadata or {}


class ProviderUnavailableError(LLMError):
    """Raised when a provider cannot be reached or is not configured."""


class ProviderTimeoutError(LLMError):
    """Raised when a provider request exceeds its configured timeout."""


class RateLimitError(LLMError):
    """Raised when a provider rejects a request due to rate limiting (HTTP 429)."""


class PaidModelRestrictedError(LLMError):
    """Raised when a paid model is requested while paid API usage is disabled."""


class BudgetExceededError(LLMError):
    """Raised when a request would exceed configured monthly or project budgets."""


class StructuredOutputError(LLMError):
    """Raised when structured JSON output is invalid or unsupported."""


class ModelNotConfiguredError(LLMError):
    """Raised when no model is configured for the requested provider or task."""


class AllProvidersFailedError(LLMError):
    """Raised when both primary and fallback providers fail."""

    def __init__(
        self,
        message: str,
        *,
        errors: list[dict[str, Any]],
        request_metadata: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message, request_metadata=request_metadata)
        self.errors = errors
