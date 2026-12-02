"""Mocked unit tests for OpenRouter, Ollama, ModelRouter, and cost controls."""

import httpx
import pytest

from app.core.config import Settings
from app.llm import (
    AllProvidersFailedError,
    LLMProvider,
    LLMProviderName,
    LLMRequest,
    ModelInfo,
    ModelRegistry,
    ModelRouter,
    OllamaProvider,
    OpenRouterProvider,
    ProviderTimeoutError,
    RateLimitError,
    StructuredOutputError,
    TaskRoutingRule,
    TaskType,
)


def _settings(**overrides: object) -> Settings:
    defaults: dict[str, object] = {
        "paid_api_enabled": False,
        "openrouter_free_only": True,
        "monthly_api_budget": 0.0,
        "project_api_budget": 0.0,
        "openrouter_api_key": "test-key",
        "default_cloud_model": "meta-llama/llama-3.1-8b-instruct:free",
        "default_local_model": "llama3.1:8b",
    }
    defaults.update(overrides)
    return Settings(**defaults)  # type: ignore[arg-type]


async def test_openrouter_generate_and_structured() -> None:
    """OpenRouterProvider parses completions, structured JSON, and usage tokens."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/models"):
            return httpx.Response(
                200,
                json={
                    "data": [
                        {
                            "id": "meta-llama/llama-3.1-8b-instruct:free",
                            "name": "Llama 3.1 8B Free",
                            "supported_parameters": ["response_format"],
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "model": "meta-llama/llama-3.1-8b-instruct:free",
                "choices": [{"message": {"content": '{"ok": true}'}}],
                "usage": {"prompt_tokens": 12, "completion_tokens": 5, "total_tokens": 17},
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenRouterProvider(
        api_key="sk-secret",
        default_model="meta-llama/llama-3.1-8b-instruct:free",
        backoff_seconds=0.0,
        client=client,
    )
    req = LLMRequest(user_message="Return JSON", task_type=TaskType.GENERATION)
    res = await provider.generate_structured(req)
    assert res.parsed_json == {"ok": True}
    assert res.usage.total_tokens == 17
    assert res.estimated_cost is None

    health = await provider.health_check()
    assert health.available is True
    models = await provider.get_available_models()
    assert len(models) == 1
    assert models[0].is_free is True


async def test_openrouter_rate_limit_and_timeout() -> None:
    """OpenRouter classifies 429 rate limits and timeouts accurately."""

    def rate_limit_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(429, json={"error": "rate limited"})

    rl_client = httpx.AsyncClient(transport=httpx.MockTransport(rate_limit_handler))
    rl_provider = OpenRouterProvider(
        api_key="sk-secret",
        default_model="meta-llama/llama-3.1-8b-instruct:free",
        max_retries=1,
        backoff_seconds=0.0,
        client=rl_client,
    )
    with pytest.raises(RateLimitError):
        await rl_provider.generate(LLMRequest(user_message="hi"))

    def timeout_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out")

    to_client = httpx.AsyncClient(transport=httpx.MockTransport(timeout_handler))
    to_provider = OpenRouterProvider(
        api_key="sk-secret",
        default_model="meta-llama/llama-3.1-8b-instruct:free",
        max_retries=0,
        backoff_seconds=0.0,
        client=to_client,
    )
    with pytest.raises(ProviderTimeoutError):
        await to_provider.generate(LLMRequest(user_message="hi"))


async def test_ollama_generate_and_invalid_json() -> None:
    """OllamaProvider handles text, structured JSON, health, and invalid JSON errors."""

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/api/tags"):
            return httpx.Response(200, json={"models": [{"name": "llama3.1:8b"}]})
        return httpx.Response(
            200,
            json={
                "model": "llama3.1:8b",
                "message": {"content": "not json"},
                "prompt_eval_count": 10,
                "eval_count": 4,
            },
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OllamaProvider(default_model="llama3.1:8b", client=client)

    health = await provider.health_check()
    assert health.available is True
    text_res = await provider.generate(LLMRequest(user_message="hello"))
    assert text_res.content == "not json"
    assert text_res.estimated_cost is None

    with pytest.raises(StructuredOutputError):
        await provider.generate_structured(LLMRequest(user_message="hello"))


async def test_router_fallback_and_all_failed() -> None:
    """Router falls back from OpenRouter to Ollama and preserves metadata if both fail."""

    def fail_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503, json={"error": "down"})

    def ok_ollama_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "llama3.1:8b",
                "message": {"content": "fallback ok"},
                "prompt_eval_count": 5,
                "eval_count": 3,
            },
        )

    or_provider = OpenRouterProvider(
        api_key="sk-test",
        default_model="meta-llama/llama-3.1-8b-instruct:free",
        max_retries=0,
        client=httpx.AsyncClient(transport=httpx.MockTransport(fail_handler)),
    )
    ol_provider = OllamaProvider(
        default_model="llama3.1:8b",
        client=httpx.AsyncClient(transport=httpx.MockTransport(ok_ollama_handler)),
    )

    settings = _settings()
    router = ModelRouter(
        settings=settings,
        providers={
            LLMProviderName.OPENROUTER: or_provider,
            LLMProviderName.OLLAMA: ol_provider,
        },
    )

    res = await router.route(
        LLMRequest(
            user_message="hello",
            task_type=TaskType.RESEARCH,
            metadata={"trace_id": "abc-123"},
        )
    )
    assert res.provider == LLMProviderName.OLLAMA
    assert res.content == "fallback ok"
    records = router.usage_tracker.list_records()
    assert [r.status for r in records] == ["failed", "success"]

    # Both fail -> AllProvidersFailedError with preserved metadata
    failing_ollama = OllamaProvider(
        default_model="llama3.1:8b",
        client=httpx.AsyncClient(transport=httpx.MockTransport(fail_handler)),
    )
    failing_router = ModelRouter(
        settings=settings,
        providers={
            LLMProviderName.OPENROUTER: or_provider,
            LLMProviderName.OLLAMA: failing_ollama,
        },
    )
    with pytest.raises(AllProvidersFailedError) as exc_info:
        await failing_router.route(
            LLMRequest(
                user_message="hello",
                task_type=TaskType.RESEARCH,
                metadata={"trace_id": "xyz-999"},
            )
        )
    assert exc_info.value.request_metadata == {"trace_id": "xyz-999"}
    assert len(exc_info.value.errors) == 2


async def test_paid_model_blocked_when_paid_api_disabled() -> None:
    """Paid models are rejected and recorded as blocked when PAID_API_ENABLED=false."""

    def ok_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "should not run"}}]})

    or_provider = OpenRouterProvider(
        api_key="sk-test",
        default_model="openai/gpt-4o",
        client=httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)),
    )
    settings = _settings(default_cloud_model="openai/gpt-4o", paid_api_enabled=False)
    registry = ModelRegistry(settings)
    registry.set_routing_rule(
        TaskRoutingRule(
            task_type=TaskType.GENERATION,
            preferred_provider=LLMProviderName.OPENROUTER,
            preferred_model="openai/gpt-4o",
            fallback_provider=None,
        )
    )
    providers: dict[LLMProviderName, LLMProvider] = {LLMProviderName.OPENROUTER: or_provider}
    router = ModelRouter(settings=settings, providers=providers, registry=registry)

    with pytest.raises(AllProvidersFailedError):
        await router.route(LLMRequest(user_message="hello", task_type=TaskType.GENERATION))

    records = router.usage_tracker.list_records()
    assert len(records) == 1
    assert records[0].status == "blocked"


async def test_router_respects_capability_and_non_llm_tasks() -> None:
    """Router skips incapable fallback models and rejects non-LLM tasks."""
    settings = _settings()
    registry = ModelRegistry(settings)
    registry.register_model(
        ModelInfo(
            provider=LLMProviderName.OLLAMA,
            model_id="llama3.1:8b",
            display_name="llama3.1:8b",
            is_free=True,
            supports_structured_output=False,
        )
    )

    def fail_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    router = ModelRouter(
        settings=settings,
        registry=registry,
        providers={
            LLMProviderName.OPENROUTER: OpenRouterProvider(
                api_key="sk-test",
                default_model="meta-llama/llama-3.1-8b-instruct:free",
                max_retries=0,
                client=httpx.AsyncClient(transport=httpx.MockTransport(fail_handler)),
            ),
            LLMProviderName.OLLAMA: OllamaProvider(
                default_model="llama3.1:8b",
                client=httpx.AsyncClient(transport=httpx.MockTransport(fail_handler)),
            ),
        },
    )

    with pytest.raises(AllProvidersFailedError) as exc_info:
        await router.route(
            LLMRequest(user_message="json", task_type=TaskType.RESEARCH),
            structured=True,
        )
    assert any("does not support structured output" in e["error"] for e in exc_info.value.errors)


async def test_zero_monthly_and_project_budgets_block_paid_requests() -> None:
    """Zero budgets mean zero permitted paid expenditure even when paid API is enabled."""

    def ok_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"choices": [{"message": {"content": "paid"}}]})

    or_provider = OpenRouterProvider(
        api_key="sk-test",
        default_model="openai/gpt-4o",
        client=httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)),
    )

    # 1. MONTHLY_API_BUDGET=0 blocks paid request
    zero_monthly = _settings(
        paid_api_enabled=True,
        openrouter_free_only=False,
        monthly_api_budget=0.0,
        project_api_budget=5.0,
        default_cloud_model="openai/gpt-4o",
    )
    reg_monthly = ModelRegistry(zero_monthly)
    reg_monthly.set_routing_rule(
        TaskRoutingRule(
            task_type=TaskType.GENERATION,
            preferred_provider=LLMProviderName.OPENROUTER,
            preferred_model="openai/gpt-4o",
            fallback_provider=None,
        )
    )
    router_zero_monthly = ModelRouter(
        settings=zero_monthly,
        providers={LLMProviderName.OPENROUTER: or_provider},
        registry=reg_monthly,
    )
    with pytest.raises(AllProvidersFailedError) as exc_monthly:
        await router_zero_monthly.route(
            LLMRequest(user_message="hi", task_type=TaskType.GENERATION, allow_paid=True)
        )
    assert "Monthly API budget is 0" in exc_monthly.value.errors[0]["error"]
    assert router_zero_monthly.usage_tracker.list_records()[0].status == "blocked"

    # 2. PROJECT_API_BUDGET=0 blocks project-scoped paid request even if monthly > 0
    zero_project = _settings(
        paid_api_enabled=True,
        openrouter_free_only=False,
        monthly_api_budget=10.0,
        project_api_budget=0.0,
        default_cloud_model="openai/gpt-4o",
    )
    reg_project = ModelRegistry(zero_project)
    reg_project.set_routing_rule(
        TaskRoutingRule(
            task_type=TaskType.GENERATION,
            preferred_provider=LLMProviderName.OPENROUTER,
            preferred_model="openai/gpt-4o",
            fallback_provider=None,
        )
    )
    router_zero_project = ModelRouter(
        settings=zero_project,
        providers={LLMProviderName.OPENROUTER: or_provider},
        registry=reg_project,
    )
    with pytest.raises(AllProvidersFailedError) as exc_proj:
        await router_zero_project.route(
            LLMRequest(
                user_message="hi",
                task_type=TaskType.GENERATION,
                allow_paid=True,
                project_id="proj-1",
            )
        )
    assert "Project API budget is 0" in exc_proj.value.errors[0]["error"]
    assert router_zero_project.usage_tracker.list_records()[0].status == "blocked"


async def test_positive_budget_exhaustion_and_unpriced_accounting_guard() -> None:
    """Positive budgets allow verified usage until exhausted and block unpriced paid usage."""
    from app.llm import UsageRecord, UsageTracker

    def ok_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "model": "openai/gpt-4o",
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
            },
        )

    or_provider = OpenRouterProvider(
        api_key="sk-test",
        default_model="openai/gpt-4o",
        client=httpx.AsyncClient(transport=httpx.MockTransport(ok_handler)),
    )
    settings = _settings(
        paid_api_enabled=True,
        openrouter_free_only=False,
        monthly_api_budget=5.0,
        project_api_budget=2.0,
        default_cloud_model="openai/gpt-4o",
    )
    registry = ModelRegistry(settings)
    registry.set_routing_rule(
        TaskRoutingRule(
            task_type=TaskType.GENERATION,
            preferred_provider=LLMProviderName.OPENROUTER,
            preferred_model="openai/gpt-4o",
            fallback_provider=None,
        )
    )

    tracker = UsageTracker()
    tracker.record(
        UsageRecord(
            provider=LLMProviderName.OPENROUTER,
            model="openai/gpt-4o",
            task=TaskType.GENERATION,
            status="success",
            is_paid=True,
            estimated_cost=1.5,
            project_id="proj-a",
        )
    )
    router = ModelRouter(
        settings=settings,
        providers={LLMProviderName.OPENROUTER: or_provider},
        registry=registry,
        usage_tracker=tracker,
    )

    # First call succeeds (1.5 < 2.0 project budget, 1.5 < 5.0 monthly budget),
    # and records unpriced paid usage (estimated_cost=None).
    res = await router.route(
        LLMRequest(
            user_message="hi",
            task_type=TaskType.GENERATION,
            allow_paid=True,
            project_id="proj-a",
        )
    )
    assert res.content == "ok"

    # Subsequent paid call is blocked because prior paid call lacked verified cost accounting
    with pytest.raises(AllProvidersFailedError) as exc_unpriced:
        await router.route(
            LLMRequest(
                user_message="hi again",
                task_type=TaskType.GENERATION,
                allow_paid=True,
                project_id="proj-a",
            )
        )
    assert "lacks verified cost accounting" in exc_unpriced.value.errors[0]["error"]

    # Exhausted project budget blocks project-scoped request
    tracker_exhausted = UsageTracker()
    tracker_exhausted.record(
        UsageRecord(
            provider=LLMProviderName.OPENROUTER,
            model="openai/gpt-4o",
            task=TaskType.GENERATION,
            status="success",
            is_paid=True,
            estimated_cost=2.0,
            project_id="proj-b",
        )
    )
    router_exhausted = ModelRouter(
        settings=settings,
        providers={LLMProviderName.OPENROUTER: or_provider},
        registry=registry,
        usage_tracker=tracker_exhausted,
    )
    with pytest.raises(AllProvidersFailedError) as exc_exhausted:
        await router_exhausted.route(
            LLMRequest(
                user_message="hi",
                task_type=TaskType.GENERATION,
                allow_paid=True,
                project_id="proj-b",
            )
        )
    assert "Project API budget exceeded" in exc_exhausted.value.errors[0]["error"]
