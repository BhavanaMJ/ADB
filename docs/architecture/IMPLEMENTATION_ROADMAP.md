# Implementation Roadmap

## Phase 0 — Repository and Engineering Foundation (Completed)
- Monorepo directory structure (`frontend/`, `backend/`, `dataset_templates/`, `prompts/`, `schemas/`, `projects/`, `docs/`, `scripts/`).
- FastAPI backend skeleton with configuration, structured logging, health endpoint, `ruff`, `mypy`, and `pytest`.
- React + TypeScript + Vite + Tailwind CSS frontend shell with ESLint and Vitest.
- Architecture documentation and developer scripts.

## Phase 1 — Database, Storage, and LLM Gateway (Completed)
- SQLite + SQLAlchemy 2.x models (`Project`, `DatasetSpecification`, `ModelConfiguration`) and Alembic migrations (`4a5b40d98594`).
- Local filesystem storage service under `projects/` with path traversal protection and atomic writes.
- Provider-independent LLM gateway supporting OpenRouter and Ollama with cost controls and explicit fallback.
- Project management, specification versioning, storage, and LLM REST APIs connected to the React dashboard.

## Phase 2 — Agent Implementations and LangGraph Workflows (Completed)
- Implemented the eight specialized agents (`planner`, `researcher`, `synthesizer`, `curator`, `validator`, `reviewer`, `benchmarker`, `exporter`) with shared Pydantic v2 contracts.
- Wired LangGraph `StateGraph` orchestration, conditional transitions, revision loops, and `WorkflowWorker` background execution.
- Integrated versioned `prompts/`, `schemas/`, and `dataset_templates/` registries and workflow UI controls.

## Phase 3 — Validation, Benchmarking, and Export (Completed)
- Automated deterministic schema/quality validation (`app/validators/`) and non-destructive deduplication pipelines.
- Deterministic dataset profiling, transparent quality metrics, optional reproducible splits, and leakage detection (`app/benchmarking/`).
- Dataset card generation (`07_packaging/README.md`), JSONL/Parquet/Hugging Face exports, export manifests, and ChatGPT QA review packages (`app/exporting/`).
- `DatasetArtifact` persistence (`425dc59641eb`), artifact/quality/benchmark/export APIs, and React Phase 3 dashboards.

## Phase 4 — Production Hardening & Cloud Readiness (Completed)
- Optional PostgreSQL database engine/pooling (`psycopg[binary]`) and Alembic cross-database compatibility, with explicit fail-closed checkpoint provider guards.
- Optional S3/MinIO object-storage adapter (`S3Storage`) with reversible staged archival and fail-closed `LocalStorage` enforcement for atomic exports.
- Request correlation (`X-Request-ID`), `/ready` readiness probe, Prometheus `/metrics`, configurable `memory`/`redis` API rate limiting, and multi-stage Docker + Compose packaging.

## Phase 5 — Data Acquisition & Provenance Engine (Completed)
- Modular `app/acquisition/` subsystem with `SourceProvider` registry, official Openverse and Wikimedia Commons discovery adapters, and local tabular import (CSV, JSON, JSONL, optional Parquet).
- SSRF-protected bounded streaming downloads (`SafeHttpDownloader` with HTTPS enforcement, allowlisted hosts, DNS IP validation, redirect validation, MIME/size/SHA-256 verification).
- SQLite `AcquisitionRun` & `AcquiredSourceItem` models (`3d0fbcbb2395`), immutable provenance manifests (`01_research/acquisitions/{run_id}/`), conservative license evidence (`commercial_ready=false`, `release_ready=false`, `rights_review_required=true`), Researcher/Synthesizer provenance separation, and React `AcquisitionPanel`.

