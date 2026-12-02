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
- `MONTHLY_API_BUDGET=0` and `PROJECT_API_BUDGET=0` are enforced as **zero permitted paid expenditure** (not unlimited). Any paid request is rejected with `BudgetExceededError` when the applicable budget is `<= 0` or exhausted.
- If prior successful paid requests lack verified cost accounting (`estimated_cost=None`), or if budget accounting is unavailable, subsequent paid requests are blocked to prevent unmonitored spend.
- Paid models are rejected and recorded as `blocked` when paid access is disabled.
- Fallback never silently switches to a paid model or an incapable model.
- If all configured providers fail, `AllProvidersFailedError` is raised with the full error list and original `request_metadata` preserved.

## 4. Limitations

- `UsageTracker` is currently in-memory only; it does not persist spend across process restarts or synchronize across concurrent worker processes. **Paid API access (`PAID_API_ENABLED`) must remain disabled until persistent, concurrency-safe budget accounting is implemented.**
