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
| Database & ORM | SQLite + SQLAlchemy | Local-first relational persistence | Phase 1+ |
| Migrations | Alembic | Versioned database schema migrations | Phase 1+ |
| Dataset Storage | Local filesystem (`projects/`) | Portable dataset artifacts | Phase 0 (dir) / Phase 1+ |

