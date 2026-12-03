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

## Phase 6 — Human Review, Rights & Release Governance (Completed)
- Dedicated `app/reviews/` subsystem with `ReviewCase`, `ReviewDecision`, `RightsReview`, `ReleaseRecord`, and append-only `AuditEvent` models (`4e24ab0453bf`).
- Cryptographic `EvidenceCollector` verifying export manifests, file SHA-256 checksums, validation/benchmark reports, ChatGPT review results, and export-referenced source provenance.
- Deterministic 7-gate `ReleaseGateEngine` separating quality, provenance, commercial-use, redistribution, attribution, and human approval by intended use.
- Immutable canonical release snapshots (`08_governance/releases/v{N}/`), non-destructive withdrawal, FastAPI `/api/v1/reviews` & `/api/v1/releases` endpoints, and React `GovernancePanel`.

## Phase 7 — Identity, Authentication & Role-Based Access Control (Completed)
- Local Argon2id authentication, revocable opaque server-side sessions (`users`, `user_sessions`, `project_memberships`, Alembic `fcf55dd95cc9`), HttpOnly cookies, and double-submit + Origin CSRF protection (`app/auth/`).
- Project-scoped RBAC (`ADMIN`, `PROJECT_OWNER`, `CONTRIBUTOR`, `REVIEWER`, `VIEWER`) enforced across all project, workflow, acquisition, artifact, and governance API routes.
- Secure CLI first-administrator bootstrap (`python -m app.auth.bootstrap`), authenticated governance actor binding (`actor_user_id`), and React login + admin/membership UI.

## Phase 8 — Dataset Intelligence & Generation Optimization (Completed)
- Text and tabular specification diagnostics (`SpecIntelligenceAnalyzer`), text duplicate/near-duplicate/imbalance/boilerplate/edge-case analysis (`TextIntelligenceAnalyzer`), and non-destructive tabular schema/null/type/outlier/correlation/leakage analysis (`TabularIntelligenceAnalyzer`).
- Measured vs. heuristic coverage analysis (`CoverageAnalyzer`), versioned `DatasetIntelligenceReport` persistence (`ArtifactType.INTELLIGENCE`), fail-closed schema/category-guarded targeted regeneration (`TargetedRegenerator`), and React `IntelligencePanel` with project-role awareness.

## Phase 9 — Intelligence-Aware Workflow Orchestration (In Progress / Implemented on Branch)
- Integrated Phase 8 `spec_diagnostics` (pre-acquisition/generation blocking gate) and automatic `intelligence_analysis` into `app/workflows/graph.py`.
- Added workflow-scoped `enable_targeted_regeneration` opt-in (`default=False` across `WorkflowRun`, Alembic `3da439239ad1`, `WorkflowStartRequest`, `WorkflowGraphState`, and `WorkflowPanel`), bounded `targeted_regeneration` -> `curator` -> `validator` -> `intelligence_analysis` loop, checkpointed recovery state, and React workflow opt-in/summary UI.

