"""Centralized LLM model router with cost controls and explicit fallback."""

from typing import Any

from app.core.config import Settings
from app.core.logging import get_logger
from app.llm.base import LLMProvider
from app.llm.exceptions import (
    AllProvidersFailedError,
    BudgetExceededError,
    LLMError,
    ModelNotConfiguredError,
    PaidModelRestrictedError,
)
from app.llm.model_registry import ModelRegistry, TaskRoutingRule
from app.llm.providers.openrouter import is_openrouter_free_model
from app.llm.schemas import (
    LLMProviderName,
    LLMRequest,
    LLMResponse,
    ModelInfo,
    ProviderHealth,
    UsageRecord,
)
from app.llm.usage_tracker import UsageTracker

logger = get_logger(__name__)


class ModelRouter:
    """Routes LLM requests across configured providers with cost and capability guards."""

    def __init__(
        self,
        *,
        settings: Settings,
        providers: dict[LLMProviderName, LLMProvider],
        registry: ModelRegistry | None = None,
        usage_tracker: UsageTracker | None = None,
    ) -> None:
        self._settings = settings
        self._providers = providers
        self._registry = registry or ModelRegistry(settings)
        self._tracker = usage_tracker or UsageTracker()

    @property
    def registry(self) -> ModelRegistry:
        """Return the active ModelRegistry."""
        return self._registry

    @property
    def usage_tracker(self) -> UsageTracker:
        """Return the active UsageTracker."""
        return self._tracker

    def _is_model_paid(self, provider: LLMProviderName, model_id: str) -> bool:
        """Determine whether a model requires paid API usage."""
        if provider == LLMProviderName.OLLAMA:
            return False
        registered = self._registry.get_model_info(provider, model_id)
        if registered is not None:
            return not registered.is_free
        return not is_openrouter_free_model(model_id)

    def _enforce_cost_controls(
        self,
        *,
        provider: LLMProviderName,
        model_id: str,
        request: LLMRequest,
    ) -> None:
        """Enforce PAID_API_ENABLED, OPENROUTER_FREE_ONLY, and budget limits."""
        is_paid = self._is_model_paid(provider, model_id)
        if is_paid and (
            not self._settings.paid_api_enabled
            or (
                provider == LLMProviderName.OPENROUTER
                and self._settings.openrouter_free_only
            )
            or not request.allow_paid
        ):
            self._tracker.record(
                UsageRecord(
                    provider=provider,
                    model=model_id,
                    task=request.task_type,
                    status="blocked",
                    project_id=request.project_id,
                    error_message="Paid model usage is disabled",
                    request_metadata=request.metadata,
                )
            )
            raise PaidModelRestrictedError(
                f"Paid model {model_id!r} on {provider.value} is blocked "
                "while paid API is disabled",
                provider=provider.value,
                model=model_id,
                request_metadata=request.metadata,
            )

        if is_paid:
            if not hasattr(self._tracker, "total_verified_cost") or not hasattr(
                self._tracker, "has_unpriced_paid_usage"
            ):
                raise BudgetExceededError(
                    "Paid usage blocked: budget accounting is unavailable",
                    provider=provider.value,
                    model=model_id,
                    request_metadata=request.metadata,
                )

            if self._settings.monthly_api_budget <= 0:
                self._record_blocked(
                    provider=provider,
                    model_id=model_id,
                    request=request,
                    reason="Monthly API budget is 0; paid usage is not permitted",
                )
                raise BudgetExceededError(
                    "Monthly API budget is 0; paid usage is not permitted",
                    provider=provider.value,
                    model=model_id,
                    request_metadata=request.metadata,
                )

            if self._tracker.has_unpriced_paid_usage():
                self._record_blocked(
                    provider=provider,
                    model_id=model_id,
                    request=request,
                    reason="Insufficient cost accounting for prior paid usage",
                )
                raise BudgetExceededError(
                    "Paid usage blocked: prior paid request lacks verified cost accounting",
                    provider=provider.value,
                    model=model_id,
                    request_metadata=request.metadata,
                )

            monthly_spent = self._tracker.total_verified_cost()
            if monthly_spent >= self._settings.monthly_api_budget:
                self._record_blocked(
                    provider=provider,
                    model_id=model_id,
                    request=request,
                    reason="Monthly API budget exceeded",
                )
                raise BudgetExceededError(
                    "Monthly API budget exceeded",
                    provider=provider.value,
                    model=model_id,
                    request_metadata=request.metadata,
                )

            if request.project_id is not None:
                if self._settings.project_api_budget <= 0:
                    self._record_blocked(
                        provider=provider,
                        model_id=model_id,
                        request=request,
                        reason="Project API budget is 0; paid usage is not permitted",
                    )
                    raise BudgetExceededError(
                        "Project API budget is 0; paid usage is not permitted",
                        provider=provider.value,
                        model=model_id,
                        request_metadata=request.metadata,
                    )

                if self._tracker.has_unpriced_paid_usage(project_id=request.project_id):
                    self._record_blocked(
                        provider=provider,
                        model_id=model_id,
                        request=request,
                        reason="Insufficient project cost accounting for prior paid usage",
                    )
                    raise BudgetExceededError(
                        "Paid usage blocked: prior project paid request lacks cost accounting",
                        provider=provider.value,
                        model=model_id,
                        request_metadata=request.metadata,
                    )

                project_spent = self._tracker.total_verified_cost(project_id=request.project_id)
                if project_spent >= self._settings.project_api_budget:
                    self._record_blocked(
                        provider=provider,
                        model_id=model_id,
                        request=request,
                        reason="Project API budget exceeded",
                    )
                    raise BudgetExceededError(
                        "Project API budget exceeded",
                        provider=provider.value,
                        model=model_id,
                        request_metadata=request.metadata,
                    )

    def _record_blocked(
        self,
        *,
        provider: LLMProviderName,
        model_id: str,
        request: LLMRequest,
        reason: str,
    ) -> None:
        """Record a blocked LLM request in the usage tracker."""
        self._tracker.record(
            UsageRecord(
                provider=provider,
                model=model_id,
                task=request.task_type,
                status="blocked",
                is_paid=self._is_model_paid(provider, model_id),
                project_id=request.project_id,
                error_message=reason,
                request_metadata=request.metadata,
            )
        )

    def _check_capability(
        self,
        *,
        provider: LLMProviderName,
        model_id: str,
        structured: bool,
    ) -> bool:
        """Verify registered model capabilities before routing or fallback."""
        if not structured:
            return True
        registered = self._registry.get_model_info(provider, model_id)
        return not (registered is not None and not registered.supports_structured_output)

    def _build_candidates(
        self,
        rule: TaskRoutingRule,
        request: LLMRequest,
    ) -> list[tuple[LLMProviderName, str]]:
        """Build ordered (provider, model) candidates from the task routing rule."""
        candidates: list[tuple[LLMProviderName, str]] = []
        if rule.preferred_provider is not None:
            model = request.model or rule.preferred_model
            candidates.append((rule.preferred_provider, model))
        if rule.fallback_provider is not None and rule.fallback_provider != rule.preferred_provider:
            fb_model = rule.fallback_model or request.model or ""
            candidates.append((rule.fallback_provider, fb_model))
        return candidates

    async def route(self, request: LLMRequest, *, structured: bool = False) -> LLMResponse:
        """Route a request through preferred and fallback providers with full auditing."""
        rule = self._registry.get_routing_rule(request.task_type)
        if not rule.llm_enabled:
            raise LLMError(
                f"Task {request.task_type.value} is configured as non-LLM (Python-only)",
                request_metadata=request.metadata,
            )

        candidates = self._build_candidates(rule, request)
        if not candidates:
            raise ModelNotConfiguredError(
                f"No providers configured for task {request.task_type.value}",
                request_metadata=request.metadata,
            )

        errors: list[dict[str, Any]] = []
        for provider_name, model_id in candidates:
            provider = self._providers.get(provider_name)
            if provider is None:
                errors.append(
                    {"provider": provider_name.value, "error": "Provider not registered"}
                )
                continue

            if not model_id:
                errors.append(
                    {
                        "provider": provider_name.value,
                        "error": f"No model configured for {provider_name.value}",
                    }
                )
                continue

            try:
                self._enforce_cost_controls(
                    provider=provider_name,
                    model_id=model_id,
                    request=request,
                )
            except (PaidModelRestrictedError, BudgetExceededError) as exc:
                errors.append(
                    {"provider": provider_name.value, "model": model_id, "error": str(exc)}
                )
                # Never silently fall back from a paid-model block if caller explicitly
                # requested a paid model, unless fallback is explicitly free.
                continue

            if not self._check_capability(
                provider=provider_name,
                model_id=model_id,
                structured=structured,
            ):
                errors.append(
                    {
                        "provider": provider_name.value,
                        "model": model_id,
                        "error": "Model does not support structured output",
                    }
                )
                continue

            scoped_request = request.model_copy(update={"model": model_id})
            try:
                response = (
                    await provider.generate_structured(scoped_request)
                    if structured
                    else await provider.generate(scoped_request)
                )
                self._tracker.record(
                    UsageRecord(
                        provider=response.provider,
                        model=response.model,
                        task=request.task_type,
                        input_tokens=response.usage.input_tokens,
                        output_tokens=response.usage.output_tokens,
                        duration_ms=response.duration_ms,
                        status="success",
                        is_paid=self._is_model_paid(response.provider, response.model),
                        estimated_cost=response.estimated_cost,
                        project_id=request.project_id,
                        request_metadata=request.metadata,
                    )
                )
                return response
            except LLMError as exc:
                logger.warning(
                    "LLM provider failed provider=%s model=%s error=%s",
                    provider_name.value,
                    model_id,
                    str(exc),
                )
                self._tracker.record(
                    UsageRecord(
                        provider=provider_name,
                        model=model_id,
                        task=request.task_type,
                        status="failed",
                        project_id=request.project_id,
                        error_message=str(exc),
                        request_metadata=request.metadata,
                    )
                )
                errors.append(
                    {"provider": provider_name.value, "model": model_id, "error": str(exc)}
                )

        raise AllProvidersFailedError(
            f"All configured providers failed for task {request.task_type.value}",
            errors=errors,
            request_metadata=request.metadata,
        )

    async def check_all_health(self) -> list[ProviderHealth]:
        """Run health checks across all registered providers."""
        results: list[ProviderHealth] = []
        for provider in self._providers.values():
            results.append(await provider.health_check())
        return results

    async def list_all_models(self) -> list[ModelInfo]:
        """Collect available models from all registered providers."""
        all_models: list[ModelInfo] = []
        for provider in self._providers.values():
            try:
                models = await provider.get_available_models()
                for m in models:
                    self._registry.register_model(m)
                all_models.extend(models)
            except LLMError as exc:
                logger.warning(
                    "Failed to list models for provider=%s: %s",
                    provider.provider_name.value,
                    str(exc),
                )
        return all_models
