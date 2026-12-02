"""REST API endpoints for LLM provider health, configuration, and models."""

from fastapi import APIRouter, Depends

from app.api.schemas import (
    LLMHealthCheckResponse,
    LLMModelsResponse,
    LLMProvidersResponse,
    LLMProviderSummary,
)
from app.auth.dependencies import get_current_user, require_authenticated_mutation
from app.core.config import Settings, get_settings
from app.database.models.auth import User
from app.llm import ModelRouter, get_model_router

router = APIRouter(prefix="/llm", tags=["llm"])


@router.post(
    "/health",
    response_model=LLMHealthCheckResponse,
    summary="Run health checks across configured LLM providers",
)
async def check_llm_health(
    _actor: User = Depends(require_authenticated_mutation),
    llm_router: ModelRouter = Depends(get_model_router),
) -> LLMHealthCheckResponse:
    """Check connectivity and readiness of OpenRouter and Ollama."""
    providers = await llm_router.check_all_health()
    return LLMHealthCheckResponse(providers=providers)


@router.get(
    "/providers",
    response_model=LLMProvidersResponse,
    summary="List configured LLM providers and cost-control flags",
)
def list_llm_providers(
    _actor: User = Depends(get_current_user),
    settings: Settings = Depends(get_settings),
) -> LLMProvidersResponse:
    """Return provider configuration summaries without exposing secrets."""
    return LLMProvidersResponse(
        providers=[
            LLMProviderSummary(
                provider="OPENROUTER",
                configured=bool(settings.openrouter_api_key),
                base_url=settings.openrouter_base_url,
                default_model=settings.default_cloud_model,
                paid_api_enabled=settings.paid_api_enabled,
                free_only=settings.openrouter_free_only,
            ),
            LLMProviderSummary(
                provider="OLLAMA",
                configured=bool(settings.ollama_base_url),
                base_url=settings.ollama_base_url,
                default_model=settings.default_local_model,
                paid_api_enabled=False,
                free_only=True,
            ),
        ]
    )


@router.get(
    "/models",
    response_model=LLMModelsResponse,
    summary="List available models from configured LLM providers",
)
async def list_llm_models(
    _actor: User = Depends(get_current_user),
    llm_router: ModelRouter = Depends(get_model_router),
) -> LLMModelsResponse:
    """Return normalized model metadata across available providers."""
    models = await llm_router.list_all_models()
    return LLMModelsResponse(models=models)
