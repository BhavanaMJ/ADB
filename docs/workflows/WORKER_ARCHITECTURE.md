# Background Worker Architecture

## 1. Overview

`backend/worker/runner.py` implements `WorkflowWorker`, a durable async background worker backed by SQLite job claiming and LangGraph's persistent `AsyncSqliteSaver` checkpointer.

## 2. Authoritative Queue, Atomic Claim & Checkpointing

1. `POST /api/v1/projects/{project_id}/workflows` validates project/specification ownership, checks for active duplicate workflows, persists a `WorkflowRun` (`status="pending"`) in SQLite, wakes the worker, and returns `202 Accepted`.
2. `WorkflowWorker._consume_loop()` polls SQLite via `WorkflowRepository.claim_next_pending()`, which uses an atomic conditional SQL `UPDATE` (`WHERE id = :id AND status = 'pending' AND cancellation_requested = false`). Two workers cannot claim the same workflow concurrently.
3. Execution uses `AsyncSqliteSaver` (`projects/adb_checkpoints.sqlite`) keyed by `thread_id = str(workflow_run_id)`.
4. Artifact writes in `SynthesizerAgent` (`batch-rev-{revision_count}.json`) and `ExporterAgent` (`export_handoff_manifest.json`) use deterministic paths with `overwrite=True` so checkpoint recovery is idempotent.

## 3. Startup Recovery & Graceful Shutdown

- On `start()`, `WorkflowWorker.recover_on_startup()` inspects all `RUNNING` workflows:
  - If `cancellation_requested=True`, transitions to `cancelled`.
  - If a persistent LangGraph checkpoint exists for `thread_id`, resets `status` to `pending` (`recovery_queued` event) so the worker resumes from the checkpoint.
  - If no checkpoint exists, marks `status="failed"` with an explicit error so no workflow remains stuck in `running`.
- On `stop()`, polling stops cleanly without discarding persisted `pending` rows in SQLite; a new worker instance discovers and executes them on startup.

## 4. Limitations

- `WorkflowWorker` uses SQLite-backed polling and `AsyncSqliteSaver`; horizontal multi-host scaling in later cloud phases will replace SQLite polling with a distributed queue and PostgreSQL checkpointer.
