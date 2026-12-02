# Implementation Roadmap

## Phase 0 — Repository and Engineering Foundation (Current)
- Monorepo directory structure (`frontend/`, `backend/`, `dataset_templates/`, `prompts/`, `schemas/`, `projects/`, `docs/`, `scripts/`).
- FastAPI backend skeleton with configuration, structured logging, health endpoint, `ruff`, `mypy`, and `pytest`.
- React + TypeScript + Vite + Tailwind CSS frontend shell with ESLint and Vitest.
- Architecture documentation and developer scripts.

## Phase 1 — Database, Storage, and LLM Gateway
- SQLite + SQLAlchemy models and Alembic migrations.
- Local filesystem storage service under `projects/`.
- Provider-agnostic LLM gateway supporting OpenRouter and Ollama via configuration.
- Project creation and configuration API endpoints and UI views.

## Phase 2 — Agent Implementations and LangGraph Workflows
- Implement the eight specialized agents (`planner`, `researcher`, `synthesizer`, `curator`, `validator`, `reviewer`, `benchmarker`, `exporter`).
- Wire LangGraph state machines and background worker execution.
- Prompt and schema registry integration (`prompts/`, `schemas/`, `dataset_templates/`).

## Phase 3 — Validation, Benchmarking, and Export
- Automated schema/quality validators and deduplication pipelines.
- Benchmarking and evaluation dashboards in the React UI.
- Dataset card generation and export formats (JSONL, Parquet, Hugging Face-compatible).

## Phase 4 — Production Hardening & Cloud Readiness
- Optional PostgreSQL and object-storage adapters.
- Observability, rate limiting, and deployment packaging.
