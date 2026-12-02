# Database Design

## 1. Overview

ADB uses **SQLAlchemy 2.x** with typed declarative mappings and **Alembic** for schema migrations. Initial local deployment uses **SQLite** with foreign-key enforcement (`PRAGMA foreign_keys=ON`) enabled on every connection.

## 2. Core Conventions

- **Primary Keys:** UUIDv4 (`sqlalchemy.Uuid(as_uuid=True)`) via `UUIDPrimaryKeyMixin`.
- **Timestamps:** UTC-aware `created_at` and `updated_at` columns enforced via `UTCDateTime` (`TypeDecorator`) so SQLite always returns `timezone.utc`-aware `datetime` objects.
- **Separation of Concerns:** FastAPI routes never expose ORM instances directly; `ProjectService` maps ORM models to Pydantic response schemas.

## 3. Tables

### `projects`
Stores dataset production projects, lifecycle status, and local workspace paths.
- Indexes: `slug` (unique), `status`, `category`.
- Status enum (`ProjectStatus`): `DRAFT`, `RESEARCHING`, `ARCHITECTURE_PENDING`, `READY_FOR_GENERATION`, `GENERATING`, `VALIDATING`, `BENCHMARKING`, `AUDITING`, `PACKAGING`, `CHATGPT_REVIEW_PENDING`, `HUMAN_RELEASE_APPROVAL`, `RELEASED`, `PAUSED`, `FAILED`, `REJECTED`, `CANCELLED`.

### `dataset_specifications`
Stores immutable, versioned dataset specifications per project.
- Foreign key: `project_id -> projects.id` (`ON DELETE CASCADE`).
- Unique constraint: `(project_id, version)`.
- JSON columns: `schema_definition`, `taxonomy`, `language_requirements`, `quality_requirements`, `generation_configuration`, `acceptance_criteria`.

### `model_configurations`
Stores configurable model registry entries for `OPENROUTER` and `OLLAMA`.
- Unique constraint: `(provider, model_name)`.
- Security rule: API keys and secrets are never persisted in this table.

## 4. Migrations

Alembic is configured in `backend/alembic.ini` and `backend/app/database/migrations/env.py` with `render_as_batch=True` for SQLite and `render_as_batch=False` for PostgreSQL. `create_db_engine()` supports SQLite (default, `PRAGMA foreign_keys=ON`) and optional PostgreSQL (`postgresql+psycopg://` with connection pooling). Note: LangGraph workflow checkpoints (`AsyncSqliteSaver`) remain SQLite-only in Phase 4, and unsupported production DB/checkpoint combinations are rejected at startup.

- Initial revision: `4a5b40d98594_initial_schema.py`.
- Phase 6 governance revision: `4e24ab0453bf_add_phase_6_review_and_release_.py` adding `review_cases`, `review_decisions`, `rights_reviews`, `release_records` (with unique constraint on `(project_id, workflow_run_id, export_version, export_digest, intended_use)`), and append-only `governance_audit_events`.
