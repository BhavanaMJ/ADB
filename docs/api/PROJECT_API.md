# Project Management & LLM API Reference

Base URL: `http://127.0.0.1:8000`

## System Health
- `GET /health` — Basic service health check.
- `GET /api/v1/system/health` — Full system health including `database_ok` and `storage_ok`.

## Projects (`/api/v1/projects`)
- `POST /api/v1/projects` — Create a project and atomically initialize its workspace (rolls back DB/workspace on partial failure).
- `GET /api/v1/projects?page=1&page_size=20&status=...` — Paginated project listing.
- `GET /api/v1/projects/{project_id}` — Retrieve project by UUID.
- `PATCH /api/v1/projects/{project_id}` — Update name, description, category, or status.
- `DELETE /api/v1/projects/{project_id}?archive=true|confirm=true` — Archive or delete a project (returns `400` if neither flag is provided).

## Dataset Specifications
- `POST /api/v1/projects/{project_id}/specifications` — Create a new immutable specification version (auto-increments `version`).
- `GET /api/v1/projects/{project_id}/specifications` — List all specification versions for a project.
- `GET /api/v1/projects/{project_id}/specifications/{specification_id}` — Retrieve a specific specification version.

## Project Storage
- `GET /api/v1/projects/{project_id}/storage` — Return workspace usage (`total_bytes`, `file_count`, `directory_count`) and file metadata.

## LLM Gateway (`/api/v1/llm`)
- `GET /api/v1/llm/providers` — List provider configuration summaries and cost-control flags (no secrets exposed).
- `POST /api/v1/llm/health` — Run live health checks against OpenRouter and Ollama.
- `GET /api/v1/llm/models` — List available models across reachable providers.
