# Technology Stack

All core technology decisions for ADB are fixed for consistency across phases:

| Layer | Technology | Purpose | Phase Introduced |
| --- | --- | --- | --- |
| Frontend UI | React 18 + TypeScript | Component-based web interface | Phase 0 |
| Frontend Build | Vite 6 | Fast dev server and production bundler | Phase 0 |
| Styling | Tailwind CSS v4 | Utility-first styling | Phase 0 |
| Backend API | Python 3.10+ & FastAPI | Typed REST API and OpenAPI contracts | Phase 0 |
| Validation / Config | Pydantic v2 & `pydantic-settings` | Schema validation and env configuration | Phase 0 |
| Backend Linting / Types | Ruff & Mypy (strict) | Code formatting, linting, static typing | Phase 0 |
| Testing | `pytest` & `Vitest` | Automated backend and frontend test suites | Phase 0 |
| Version Control | Git | Monorepo source control | Phase 0 |
| Agent Orchestration | LangGraph | Stateful multi-agent workflows | Phase 1+ |
| Cloud AI | OpenRouter | Unified access to cloud LLMs | Phase 1+ |
| Local AI | Ollama | Local LLM inference | Phase 1+ |
| Database & ORM | SQLite (default) / PostgreSQL (optional `psycopg`) + SQLAlchemy | Local-first relational persistence with optional cloud DB | Phase 1+ / Phase 4 |
| Migrations | Alembic | Versioned database schema migrations | Phase 1+ |
| Dataset Storage | Local filesystem (`projects/`, default) / S3 & MinIO (optional `boto3`) | Portable dataset artifacts & optional object storage | Phase 0 / Phase 4 |
| Observability & Protection | Prometheus (`prometheus-client`) & Redis (`redis`, optional) | Request correlation, `/ready`, `/metrics`, rate limiting | Phase 4 |
| Deployment | Docker (multi-stage) & Docker Compose | Reproducible local & optional cloud-profile containers | Phase 4 |

