# Workflow, Agent, Template & Schema API Reference

Base URL: `http://127.0.0.1:8000/api/v1`

## Registries
- `GET /agents` — List all eight registered agents, LLM usage, prompt versions, and capabilities.
- `GET /templates` — List discovered dataset templates from `dataset_templates/`.
- `GET /schemas` — List registered dataset schemas and versions from `schemas/`.

## Workflow Orchestration
- `POST /projects/{project_id}/workflows` (`202 Accepted`) — Enqueue a workflow for `specification_id`. Returns `409` if an active workflow already exists for that specification.
- `GET /projects/{project_id}/workflows` — List workflow runs for a project.
- `GET /workflows/{workflow_run_id}` — Retrieve full workflow state, `agent_runs`, and `events`.
- `GET /workflows/{workflow_run_id}/agents` — Retrieve per-agent execution records.
- `POST /workflows/{workflow_run_id}/cancel` — Request cancellation (`409` if already terminal).
- `POST /workflows/{workflow_run_id}/decision` — Supply clarification/human decision for a `waiting_for_input` workflow and re-enqueue (`409` if not waiting).

## Artifacts, Quality, Benchmark, Exports & Review (Phase 3)
- `GET /projects/{project_id}/artifacts` — List all tracked `DatasetArtifact` records for a project.
- `GET /artifacts/{artifact_id}` — Retrieve metadata for a single artifact.
- `GET /artifacts/{artifact_id}/download` — Safely download an artifact after verifying SHA-256 integrity (`403` for restricted `.db`/`.sqlite`/`.env`/secret paths; `409` on SHA-256 integrity mismatch).
- `GET /workflows/{workflow_run_id}/quality` — Retrieve workflow-scoped `validation_report.json` and `deduplication_report.json`.
- `GET /workflows/{workflow_run_id}/benchmark` — Retrieve workflow-scoped `benchmark_report.json` and `dataset_profile.json`.
- `GET /workflows/{workflow_run_id}/exports` — Retrieve workflow-scoped `export_manifest.json`, `export_version`, `available_export_versions`, review status, acceptance record, review history, and workflow artifacts (optional `?export_version=N` query parameter).
- `POST /workflows/{workflow_run_id}/review-result` — Validate (`review_performed=true`, `export_version`, and exact versioned ZIP SHA-256) and import `CHATGPT_REVIEW_RESULT.json` as unverified (`review_result_imported_unverified` for `approved`; `409` if workflow not completed; `422` on invalid payload or checksum mismatch).
- `POST /workflows/{workflow_run_id}/review-accept` — Explicitly accept a previously imported review result for a specific `export_version` with `operator_id` and `confirm_operator_reviewed=true` (`review_accepted`, keeping `commercial_ready=false`).
