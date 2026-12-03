# ADB — Autonomous Dataset Builder

**ADB (Autonomous Dataset Builder)** is an independent, modular, multi-agent dataset production platform designed with a local-first architecture that supports future cloud deployment.

> **Current Status:** Phase 8 Completed (Text + Tabular Dataset Intelligence & Targeted Regeneration) · Phase 9 Implemented on Branch (Intelligence-Aware LangGraph Workflow Orchestration with Automatic Analysis & Default-Off Opt-In Targeted Regeneration; Local-First Default Preserved).

## Architecture Overview

- **Frontend:** React + TypeScript + Vite + Tailwind CSS (`frontend/`)
- **Backend:** Python + FastAPI (`backend/`)
- **Orchestration (Phase 1+):** LangGraph
- **AI Providers (Phase 1+):** OpenRouter (cloud) and Ollama (local)
- **Database (Phase 1+):** SQLite (default) + optional PostgreSQL (`psycopg`), SQLAlchemy, Alembic
- **Dataset Storage:** Local filesystem (`projects/`, default) + optional S3/MinIO (`S3Storage`, exports remain `LocalStorage`-only)
- **Observability & Protection (Phase 4):** Request correlation (`X-Request-ID`), `/ready`, `/metrics` (Prometheus), configurable rate limiting (`memory` / `redis`), and Docker Compose packaging
- **Testing:** `pytest` (backend), `Vitest` (frontend)

## Repository Layout

```text
ADB/
├── frontend/            # React + TypeScript + Vite + Tailwind CSS UI
├── backend/             # FastAPI backend, agent modules, worker, tests
├── dataset_templates/   # Reusable dataset templates (Phase 1+)
├── prompts/             # Versioned agent prompt templates (Phase 1+)
├── schemas/             # JSON/dataset schemas (Phase 1+)
├── projects/            # Local filesystem dataset project storage
├── docs/                # Architecture documentation and phase reports
└── scripts/             # Development setup, startup, and verification scripts
```

## Quick Start

### 1. Environment Configuration

```bash
cp .env.example .env
```

### 2. Setup Dependencies

```bash
./scripts/setup.sh
```

### 3. Run Development Servers

```bash
./scripts/dev.sh
```

- Backend API: `http://127.0.0.1:8000` (Health check: `GET /health` and `GET /api/v1/health`)
- Frontend UI: `http://127.0.0.1:5173`

### 4. Run Verification Checks

```bash
./scripts/verify.sh
```

## Documentation

- [System Architecture](docs/architecture/SYSTEM_ARCHITECTURE.md)
- [Tech Stack](docs/architecture/TECH_STACK.md)
- [Repository Structure](docs/architecture/REPOSITORY_STRUCTURE.md)
- [Development Guidelines](docs/architecture/DEVELOPMENT_GUIDELINES.md)
- [Implementation Roadmap](docs/architecture/IMPLEMENTATION_ROADMAP.md)
- [Database Design](docs/database/DATABASE_DESIGN.md)
- [Entity Relationship Diagram](docs/database/ENTITY_RELATIONSHIP_DIAGRAM.md)
- [Storage Architecture](docs/storage/STORAGE_ARCHITECTURE.md)
- [LLM Gateway Architecture](docs/llm/LLM_GATEWAY_ARCHITECTURE.md)
- [Project & LLM API Reference](docs/api/PROJECT_API.md)
- [Workflow & Agent API Reference](docs/api/WORKFLOW_API.md)
- [Agent Architecture](docs/agents/AGENT_ARCHITECTURE.md)
- [Agent Catalog](docs/agents/AGENT_CATALOG.md)
- [LangGraph Workflows](docs/workflows/LANGGRAPH_WORKFLOWS.md)
- [Worker Architecture](docs/workflows/WORKER_ARCHITECTURE.md)
- [Validation Engine](docs/validation/VALIDATION_ENGINE.md)
- [Deduplication Pipeline](docs/validation/DEDUPLICATION.md)
- [Benchmark Engine](docs/benchmarking/BENCHMARK_ENGINE.md)
- [Export Formats](docs/exporting/EXPORT_FORMATS.md)
- [Production Deployment & Cloud Readiness](docs/deployment/PRODUCTION_DEPLOYMENT.md)
- [Data Acquisition & Provenance](docs/acquisition/DATA_ACQUISITION_AND_PROVENANCE.md)
- [Review & Release Governance](docs/governance/REVIEW_AND_RELEASE_GOVERNANCE.md)
- [Governance API Reference](docs/api/GOVERNANCE_API.md)
- [Identity, Auth & RBAC](docs/auth/IDENTITY_AND_RBAC.md)
- [Phase 4 Completion Report](docs/reports/PHASE_4_COMPLETION_REPORT.md)
- [Phase 5 Completion Report](docs/reports/PHASE_5_COMPLETION_REPORT.md)
- [Phase 6 Completion Report](docs/reports/PHASE_6_COMPLETION_REPORT.md)
- [Dataset Cards](docs/exporting/DATASET_CARDS.md)
- [ChatGPT Review Package](docs/exporting/CHATGPT_REVIEW_PACKAGE.md)
- [Phase 0 Completion Report](docs/reports/PHASE_0_COMPLETION_REPORT.md)
- [Phase 1 Completion Report](docs/reports/PHASE_1_COMPLETION_REPORT.md)
- [Phase 2 Completion Report](docs/reports/PHASE_2_COMPLETION_REPORT.md)
- [Phase 3 Completion Report](docs/reports/PHASE_3_COMPLETION_REPORT.md)

