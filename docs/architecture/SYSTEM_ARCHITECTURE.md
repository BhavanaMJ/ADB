# System Architecture

## 1. Design Philosophy

ADB (Autonomous Dataset Builder) is built as a **local-first**, modular, multi-agent dataset production platform. Every component is decoupled behind explicit interfaces so the system can run entirely on a developer's workstation (using SQLite, local filesystem storage, and Ollama) while remaining ready for future cloud deployment (PostgreSQL, object storage, and OpenRouter).

## 2. High-Level Components

```text
+-----------------------+         HTTP / JSON          +------------------------+
|   Frontend (React)    | <--------------------------> |   Backend (FastAPI)    |
|  Vite + Tailwind CSS  |                              |  app/api/ + app/core/  |
+-----------------------+                              +-----------+------------+
                                                                   |
                                           +-----------------------+-----------------------+
                                           |                                               |
                                           v                                               v
                               +-----------------------+                       +-----------------------+
                               |  Workflows & Agents   |                       |  Persistence & Files  |
                               |  LangGraph + 8 Agents |                       |  SQLite + projects/   |
                               +-----------+-----------+                       +-----------------------+
                                           |
                                           v
                               +-----------------------+
                               |     LLM Gateway       |
                               |  OpenRouter / Ollama  |
                               +-----------------------+
```

## 3. Backend Subsystems

- **`app/api/`**: FastAPI routers and Pydantic request/response contracts.
- **`app/core/`**: Environment-backed configuration (`pydantic-settings` with fail-closed production validation), structured JSON logging with `X-Request-ID` correlation, Prometheus metrics (`metrics.py`), and configurable API rate limiting (`rate_limit.py`, Phase 4).
- **`app/database/`**: SQLAlchemy models, session management, and Alembic migrations (Phase 1+).
- **`app/llm/`**: Provider-agnostic LLM abstraction supporting OpenRouter and Ollama without hardcoded model names (Phase 1+).
- **`app/registries/`**: Centralized Prompt (`prompts/`), Schema (`schemas/`), and Dataset Template (`dataset_templates/`) registries (Phase 2).
- **`app/workflows/`**: LangGraph state graphs orchestrating multi-agent pipelines (Phase 2).
- **`app/agents/`**: Eight specialized agent packages (Phase 1+):
  1. `planner` — Dataset specification, task decomposition, and schema planning.
  2. `researcher` — Domain grounding, reference gathering, and seed extraction.
  3. `synthesizer` — Sample generation and augmentation.
  4. `curator` — Filtering, deduplication, and formatting.
  5. `validator` — Structural, schema, and constraint validation.
  6. `reviewer` — Quality critique and iterative refinement.
  7. `benchmarker` — Evaluation metrics and benchmark scoring.
  8. `exporter` — Packaging, dataset cards, and export artifacts.
- **`app/validators/`**, **`app/benchmarking/`**, **`app/exporting/`**, **`app/acquisition/`**, **`app/reviews/`**, **`app/services/`**, **`app/storage/`**: Reusable domain services decoupled from HTTP and agent orchestration (Phase 3 adds workflow-scoped deterministic validation, deduplication, profiling/benchmarking, dataset cards, immutable versioned exports, and ChatGPT review packaging; Phase 5 adds `app/acquisition/` for Openverse/Wikimedia discovery, SSRF-safe downloads, local tabular import, and immutable provenance manifests; Phase 6 adds `app/reviews/` for evidence-bound human review, per-source rights decisions, deterministic 7-gate release evaluation, immutable release snapshots, and append-only audit history).
- **`worker/`**: Background job execution for long-running dataset pipelines (Phase 1+).

## 4. Phase 0 Scope

In Phase 0, only the repository skeleton, configuration, logging, FastAPI health endpoint, React/Vite shell, documentation, scripts, and baseline tests are implemented. No AI agents, LLM integrations, database schemas, or dataset generation logic are active yet.

