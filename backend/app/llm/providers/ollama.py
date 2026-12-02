"""Ollama local LLM provider implementation."""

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


class OllamaProvider(LLMProvider):
    """Async Ollama local provider communicating over HTTP API."""

    provider_name = LLMProviderName.OLLAMA

    def __init__(
        self,
        *,
        base_url: str = "http://localhost:11434",
        default_model: str = "",
        timeout: float = 30.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        self._base_url = base_url.rstrip("/")
        self._default_model = default_model
        self._timeout = timeout
        self._client = client

    def _resolve_model(self, request: LLMRequest) -> str:
        model = request.model or self._default_model
        if not model:
            raise ModelNotConfiguredError(
                "No Ollama model configured for request",
                provider=self.provider_name.value,
                request_metadata=request.metadata,
            )
        return model

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout: float,
        model: str | None = None,
        request_metadata: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Execute an HTTP request against the local Ollama server."""
        url = f"{self._base_url}{path}"
        try:
            if self._client is not None:
                response = await self._client.request(
                    method,
                    url,
                    json=json_body,
                    timeout=timeout,
                )
            else:
                async with httpx.AsyncClient(timeout=timeout) as client:
                    response = await client.request(method, url, json=json_body)
        except httpx.TimeoutException as exc:
            raise ProviderTimeoutError(
                f"Ollama request timed out after {timeout}s",
                provider=self.provider_name.value,
                model=model,
                request_metadata=request_metadata,
            ) from exc
        except httpx.RequestError as exc:
            raise ProviderUnavailableError(
                f"Ollama server unreachable at {self._base_url}: {type(exc).__name__}",
                provider=self.provider_name.value,
                model=model,
                request_metadata=request_metadata,
            ) from exc

        if response.status_code >= 400:
            raise ProviderUnavailableError(
                f"Ollama error (HTTP {response.status_code})",
                provider=self.provider_name.value,
                model=model,
                request_metadata=request_metadata,
            )

        payload: dict[str, Any] = response.json()
        return payload

    async def generate(self, request: LLMRequest) -> LLMResponse:
        """Generate a text completion using Ollama /api/chat."""
        model = self._resolve_model(request)
        timeout = request.timeout or self._timeout
        options: dict[str, Any] = {"temperature": request.temperature}
        if request.max_tokens is not None:
            options["num_predict"] = request.max_tokens

        body: dict[str, Any] = {
            "model": model,
            "messages": [m.model_dump() for m in request.to_messages()],
            "stream": False,
            "options": options,
        }

        started = time.perf_counter()
        logger.info("Ollama generate request model=%s task=%s", model, request.task_type.value)
        data = await self._request(
            "POST",
            "/api/chat",
            json_body=body,
            timeout=timeout,
            model=model,
            request_metadata=request.metadata,
        )
        duration_ms = (time.perf_counter() - started) * 1000.0

        message = data.get("message") or {}
        content = str(message.get("content") or "")
        input_tokens = int(data.get("prompt_eval_count") or 0)
        output_tokens = int(data.get("eval_count") or 0)

        return LLMResponse(
            provider=self.provider_name,
            model=str(data.get("model") or model),
            content=content,
            usage=TokenUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=input_tokens + output_tokens,
            ),
            duration_ms=round(duration_ms, 2),
            estimated_cost=None,
            request_metadata=request.metadata,
        )

    async def generate_structured(self, request: LLMRequest) -> LLMResponse:
        """Generate structured JSON using Ollama format='json'."""
        model = self._resolve_model(request)
        timeout = request.timeout or self._timeout
        options: dict[str, Any] = {"temperature": request.temperature}
        if request.max_tokens is not None:
            options["num_predict"] = request.max_tokens

        body: dict[str, Any] = {
            "model": model,
            "messages": [m.model_dump() for m in request.to_messages()],
            "stream": False,
            "format": "json",
            "options": options,
        }

        started = time.perf_counter()
        data = await self._request(
            "POST",
            "/api/chat",
            json_body=body,
            timeout=timeout,
            model=model,
            request_metadata=request.metadata,
        )
        duration_ms = (time.perf_counter() - started) * 1000.0

        message = data.get("message") or {}
        content = str(message.get("content") or "")
        try:
            parsed = json.loads(content)
            if not isinstance(parsed, dict):
                raise StructuredOutputError(
                    "Ollama structured output must be a JSON object",
                    provider=self.provider_name.value,
                    model=model,
                    request_metadata=request.metadata,
                )
        except json.JSONDecodeError as exc:
            raise StructuredOutputError(
                f"Invalid JSON in Ollama structured response: {exc.msg}",
                provider=self.provider_name.value,
                model=model,
                request_metadata=request.metadata,
            ) from exc

        input_tokens = int(data.get("prompt_eval_count") or 0)
        output_tokens = int(data.get("eval_count") or 0)

        return LLMResponse(
            provider=self.provider_name,
            model=str(data.get("model") or model),
            content=content,
            parsed_json=parsed,
            usage=TokenUsage(
                input_tokens=input_tokens,
                output_tokens=output_tokens,
                total_tokens=input_tokens + output_tokens,
            ),
            duration_ms=round(duration_ms, 2),
            estimated_cost=None,
            request_metadata=request.metadata,
        )

    async def health_check(self) -> ProviderHealth:
        """Check local Ollama availability via GET /api/tags."""
        started = time.perf_counter()
        try:
            data = await self._request("GET", "/api/tags", timeout=min(self._timeout, 5.0))
            latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
            models = data.get("models") or []
            return ProviderHealth(
                provider=self.provider_name,
                available=True,
                status="healthy",
                latency_ms=latency_ms,
                message=f"Ollama reachable ({len(models)} local models)",
            )
        except Exception as exc:
            return ProviderHealth(
                provider=self.provider_name,
                available=False,
                status="unavailable",
                message=str(exc),
            )

    async def get_available_models(self) -> list[ModelInfo]:
        """List locally installed Ollama models from /api/tags."""
        try:
            data = await self._request("GET", "/api/tags", timeout=min(self._timeout, 10.0))
        except ProviderUnavailableError:
            return []

        raw_models = data.get("models") or []
        models: list[ModelInfo] = []
        for item in raw_models:
            if not isinstance(item, dict) or "name" not in item:
                continue
            name = str(item["name"])
            models.append(
                ModelInfo(
                    provider=self.provider_name,
                    model_id=name,
                    display_name=name,
                    is_free=True,
                    supports_structured_output=True,
                )
            )
        return models
