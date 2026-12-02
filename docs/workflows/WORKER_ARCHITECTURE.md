# Background Worker Architecture

## 1. Overview

`backend/worker/runner.py` implements `WorkflowWorker`, an in-process async background worker started and stopped cleanly during FastAPI's `lifespan`.

## 2. Execution Flow

1. `POST /api/v1/projects/{project_id}/workflows` validates project/specification ownership, checks for active duplicate workflows, persists a `WorkflowRun` (`status="pending"`), enqueues the UUID, and returns `202 Accepted` immediately.
2. `WorkflowWorker._consume_loop()` dequeues the `workflow_run_id`, updates `WorkflowRun` to `running`, builds `AgentExecutionContext`, and executes the compiled LangGraph workflow outside the HTTP request lifecycle.
3. Callbacks persist every `AgentRun` (excluding raw record blobs) and `WorkflowEvent` transition to SQLite.
4. On completion, pause (`waiting_for_input`), cancellation, or unhandled exception, `WorkflowRun` is updated atomically with final status, timestamps, warnings, errors, and `output_summary`.

## 3. Concurrency & Duplicate Protection

- `WorkflowRepository.get_active_for_spec()` prevents starting duplicate active workflows for the same specification.
- `WorkflowWorker._active_ids` prevents duplicate in-memory enqueueing of the same `workflow_run_id`.
- `asyncio.Queue` is bound to the active event loop in `start()` and cleared in `stop()`.
