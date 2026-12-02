# LLM Gateway Architecture

## 1. Overview

`app/llm/` implements a provider-independent async LLM gateway supporting **OpenRouter** (cloud) and **Ollama** (local) behind the `LLMProvider` abstract interface.

## 2. Components

- **`base.py` & `schemas.py`:** Normalized `LLMRequest`, `LLMResponse`, `TokenUsage`, `ProviderHealth`, `ModelInfo`, and `UsageRecord` contracts.
- **`providers/openrouter.py`:** Async `httpx` client with configurable base URL, env-sourced API key (never logged), 429/5xx exponential backoff retries, timeout classification, and safe structured-output fallback.
- **`providers/ollama.py`:** Async `httpx` client communicating with `/api/tags` and `/api/chat` (`format="json"` for structured output). Never auto-pulls models.
- **`model_registry.py`:** Task-to-provider/model routing rules (`RESEARCH`, `GENERATION`, `CONTENT_REVIEW`, and non-LLM `STRUCTURAL_VALIDATION` / `BENCHMARKING`).
- **`router.py`:** `ModelRouter` enforcing cost controls, capability checks, explicit fallback, and usage auditing.
- **`usage_tracker.py`:** Records `success`, `failed`, and `blocked` attempts, token counts, latency, and verified costs (`None` when pricing is unavailable or for Ollama).

## 3. Cost Controls & Fallback Rules

- `PAID_API_ENABLED=false` and `OPENROUTER_FREE_ONLY=true` by default.
- Paid models are rejected and recorded as `blocked` when paid access is disabled.
- Fallback never silently switches to a paid model or an incapable model.
- If all configured providers fail, `AllProvidersFailedError` is raised with the full error list and original `request_metadata` preserved.
