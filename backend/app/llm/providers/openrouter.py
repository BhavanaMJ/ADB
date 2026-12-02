"""OpenRouter cloud LLM provider implementation."""

import asyncio
import json
import time
from typing import Any

import httpx

from app.core.logging import get_logger
from app.llm.base import LLMProvider
from app.llm.exceptions import (
    ModelNotConfiguredError,
    ProviderTimeoutError,
    ProviderUnavailableError,
    RateLimitError,
    StructuredOutputError,
)
from app.llm.schemas import (
    LLMProviderName,
    LLMRequest,
    LLMResponse,
    ModelInfo,
    ProviderHealth,
    TokenUsage,
)

logger = get_logger(__name__)


def is_openrouter_free_model(model_id: str, pricing: dict[str, Any] | None = None) -> bool:
    """Determine if an OpenRouter model is free based on ID suffix or zero pricing."""
    if model_id.endswith(":free"):
        return True
    if pricing:
        try:
            prompt_price = float(pricing.get("prompt", "1") or 0)
            completion_price = float(pricing.get("completion", "1") or 0)
            return prompt_price == 0.0 and completion_price == 0.0
        except (TypeError, ValueError):
            return False
    return False


class OpenRouterProvider(LLMProvider):
    """Async OpenRouter provider using httpx with retries and error classification."""

    provider_name = LLMProviderName.OPENROUTER

    def __init__(
        self,
        *,
        api_key: str,
        base_url: str = "https://openrouter.ai/api/v1",
        default_model: str = "",
        timeout: float = 30.0,
        max_retries: int = 2,
        backoff_seconds: float = 0.5,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._default_model = default_model
        self._timeout = timeout
        self._max_retries = max_retries
        self._backoff_seconds = backoff_seconds
        self._client = client

    def _headers(self) -> dict[str, str]:
        """Build request headers without ever logging sensitive values."""
        headers = {"Content-Type": "application/json"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _resolve_model(self, request: LLMRequest) -> str:
        model = request.model or self._default_model
        if not model:
            raise ModelNotConfiguredError(
                "No OpenRouter model configured for request",
                provider=self.provider_name.value,
                request_metadata=request.metadata,
            )
        return model

    async def _request_with_retry(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout: float,
        model: str | None = None,
        request_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute an HTTP request with exponential backoff on rate limits and 5xx."""
        url = f"{self._base_url}{path}"
        last_error: Exception | None = None

        for attempt in range(self._max_retries + 1):
            try:
                if self._client is not None:
                    response = await self._client.request(
                        method,
                        url,
                        headers=self._headers(),
                        json=json_body,
                        timeout=timeout,
                    )
                else:
                    async with httpx.AsyncClient(timeout=timeout) as client:
                        response = await client.request(
                            method,
                            url,
                            headers=self._headers(),
                            json=json_body,
                        )
            except httpx.TimeoutException as exc:
                last_error = ProviderTimeoutError(
                    f"OpenRouter request timed out after {timeout}s",
                    provider=self.provider_name.value,
                    model=model,
                    request_metadata=request_metadata,
                )
                if attempt < self._max_retries:
                    await asyncio.sleep(self._backoff_seconds * (2**attempt))
                    continue
                raise last_error from exc
            except httpx.RequestError as exc:
                raise ProviderUnavailableError(
                    f"OpenRouter network error: {type(exc).__name__}",
                    provider=self.provider_name.value,
                    model=model,
                    request_metadata=request_metadata,
                ) from exc

            if response.status_code == 429:
                last_error = RateLimitError(
                    "OpenRouter rate limit exceeded (HTTP 429)",
                    provider=self.provider_name.value,
                    model=model,
                    request_metadata=request_metadata,
                )
                if attempt < self._max_retries:
                    await asyncio.sleep(self._backoff_seconds * (2**attempt))
                    continue
                raise last_error

            if response.status_code in (401, 403):
                raise ProviderUnavailableError(
                    f"OpenRouter authentication failed (HTTP {response.status_code})",
                    provider=self.provider_name.value,
                    model=model,
                    request_metadata=request_metadata,
                )

            if response.status_code >= 500:
                last_error = ProviderUnavailableError(
                    f"OpenRouter server error (HTTP {response.status_code})",
                    provider=self.provider_name.value,
                    model=model,
                    request_metadata=request_metadata,
                )
                if attempt < self._max_retries:
                    await asyncio.sleep(self._backoff_seconds * (2**attempt))
                    continue
                raise last_error

            if response.status_code >= 400:
                raise ProviderUnavailableError(
                    f"OpenRouter rejected request (HTTP {response.status_code})",
                    provider=self.provider_name.value,
                    model=model,
                    request_metadata=request_metadata,
                )

            payload: dict[str, Any] = response.json()
            return payload

        assert last_error is not None
        raise last_error

    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Generate a text completion via OpenRouter chat/completions."""
        if not self._api_key:
            raise ProviderUnavailableError(
                "OpenRouter API key is not configured",
                provider=self.provider_name.value,
                request_metadata=request.metadata,
            )

        model = self._resolve_model(request)
        timeout = request.timeout or self._timeout
        body: dict[str, Any] = {
            "model": model,
            "messages": [m.model_dump() for m in request.to_messages()],
            "temperature": request.temperature,
        }
        if request.max_tokens is not None:
            body["max_tokens"] = request.max_tokens

        started = time.perf_counter()
        logger.info("OpenRouter generate request model=%s task=%s", model, request.task_type.value)
        data = await self._request_with_retry(
            "POST",
            "/chat/completions",
            json_body=body,
            timeout=timeout,
            model=model,
            request_metadata=request.metadata,
        )
        duration_ms = (time.perf_counter() - started) * 1000.0

        choices = data.get("choices") or []
        content = ""
        if choices and isinstance(choices[0], dict):
            message = choices[0].get("message") or {}
            content = str(message.get("content") or "")

        usage_raw = data.get("usage") or {}
        input_tokens = int(usage_raw.get("prompt_tokens") or 0)
        output_tokens = int(usage_raw.get("completion_tokens") or 0)
        total_tokens = int(usage_raw.get("total_tokens") or (input_tokens + output_tokens))

        return LLMResponse(
            provider=self.provider_name,
            model=str(data.get("model") or model),
            content=content,
            usage=TokenUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=total_tokens,
            ),
            duration_ms=round(duration_ms, 2),
            estimated_cost=None,
            request_metadata=request.metadata,
        )

    async def generate_structured(self, request: LLMRequest) -> LLMResponse:
        """Generate and parse a structured JSON response from OpenRouter."""
        if not self._api_key:
            raise ProviderUnavailableError(
                "OpenRouter API key is not configured",
                provider=self.provider_name.value,
                request_metadata=request.metadata,
            )

        model = self._resolve_model(request)
        timeout = request.timeout or self._timeout
        messages = [m.model_dump() for m in request.to_messages()]
        body: dict[str, Any] = {
            "model": model,
            "messages": messages,
            "temperature": request.temperature,
            "response_format": {"type": "json_object"},
        }
        if request.max_tokens is not None:
            body["max_tokens"] = request.max_tokens

        started = time.perf_counter()
        try:
            data = await self._request_with_retry(
                "POST",
                "/chat/completions",
                json_body=body,
                timeout=timeout,
                model=model,
                request_metadata=request.metadata,
            )
        except ProviderUnavailableError:
            # Not all OpenRouter models support response_format; retry without it
            # and validate JSON output directly.
            body.pop("response_format", None)
            data = await self._request_with_retry(
                "POST",
                "/chat/completions",
                json_body=body,
                timeout=timeout,
                model=model,
                request_metadata=request.metadata,
            )

        duration_ms = (time.perf_counter() - started) * 1000.0
        choices = data.get("choices") or []
        content = ""
        if choices and isinstance(choices[0], dict):
            message = choices[0].get("message") or {}
            content = str(message.get("content") or "")

        try:
            parsed = json.loads(content)
            if not isinstance(parsed, dict):
                raise StructuredOutputError(
                    "Structured output must be a JSON object",
                    provider=self.provider_name.value,
                    model=model,
                    request_metadata=request.metadata,
                )
        except json.JSONDecodeError as exc:
            raise StructuredOutputError(
                f"Invalid JSON in OpenRouter structured response: {exc.msg}",
                provider=self.provider_name.value,
                model=model,
                request_metadata=request.metadata,
            ) from exc

        usage_raw = data.get("usage") or {}
        input_tokens = int(usage_raw.get("prompt_tokens") or 0)
        output_tokens = int(usage_raw.get("completion_tokens") or 0)
        total_tokens = int(usage_raw.get("total_tokens") or (input_tokens + output_tokens))

        return LLMResponse(
            provider=self.provider_name,
            model=str(data.get("model") or model),
            content=content,
            parsed_json=parsed,
            usage=TokenUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=total_tokens,
            ),
            duration_ms=round(duration_ms, 2),
            estimated_cost=None,
            request_metadata=request.metadata,
        )

    async def health_check(self) -> ProviderHealth:
        """Check OpenRouter API availability without consuming completion tokens."""
        if not self._api_key:
            return ProviderHealth(
                provider=self.provider_name,
                available=False,
                status="unconfigured",
                message="OPENROUTER_API_KEY is not configured",
            )

        started = time.perf_counter()
        try:
            await self._request_with_retry("GET", "/models", timeout=min(self._timeout, 10.0))
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            return ProviderHealth(
                provider=self.provider_name,
                available=True,
                status="healthy",
                latency_ms=latency_ms,
                message="OpenRouter API reachable",
            )
        except Exception as exc:
            return ProviderHealth(
                provider=self.provider_name,
                available=False,
                status="unavailable",
                message=str(exc),
            )

    async def get_available_models(self) -> list[ModelInfo]:
        """Fetch available models from OpenRouter /models endpoint."""
        if not self._api_key:
            return []

        data = await self._request_with_retry("GET", "/models", timeout=min(self._timeout, 15.0))
        raw_models = data.get("data") or []
        models: list[ModelInfo] = []
        for item in raw_models:
            if not isinstance(item, dict) or "id" not in item:
                continue
            model_id = str(item["id"])
            pricing = item.get("pricing") if isinstance(item.get("pricing"), dict) else None
            supported_params = item.get("supported_parameters") or []
            supports_structured = (
                "response_format" in supported_params
                or "structured_outputs" in supported_params
            )
            models.append(
                ModelInfo(
                    provider=self.provider_name,
                    model_id=model_id,
                    display_name=str(item.get("name") or model_id),
                    is_free=is_openrouter_free_model(model_id, pricing),
                    supports_structured_output=supports_structured,
                    context_length=(
                        int(item["context_length"]) if item.get("context_length") else None
                    ),
                )
            )
        return models
