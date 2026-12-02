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
