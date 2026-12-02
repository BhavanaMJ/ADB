# Background Worker Architecture

## 1. Overview

`backend/worker/runner.py` implements `WorkflowWorker`, a durable async background worker backed by SQLite job claiming, lease-based ownership, periodic lease renewal, and LangGraph's persistent `AsyncSqliteSaver` checkpointer.

## 2. Ownership, Leases & Atomic Claiming

1. Every `WorkflowWorker` instance has a unique `worker_id` (e.g., `worker-<hex>`).
2. `WorkflowRepository.claim_pending_workflow()` atomically transitions a `PENDING` workflow to `RUNNING`, assigns `worker_id`, sets `lease_expires_at = now + lease_duration_seconds` (default `60s`), and sets `heartbeat_at = now`. Two workers cannot claim the same workflow concurrently.
3. While executing a workflow, `_lease_renewal_loop()` periodically calls `renew_lease()` (`WHERE id = :id AND status = 'running' AND worker_id = :worker_id AND lease_expires_at > now`). If renewal returns `False` or fails, `lease_lost_event` is set immediately, and `execute_workflow_run()` (`asyncio.wait({graph_task, lease_wait_task}, FIRST_COMPLETED)`) cancels `graph_task` and exits without calling finalization.
4. Persistence callbacks (`add_agent_run_if_owned()`, `add_event_if_owned()`) acquire a SQLite write lock via `verify_and_touch_ownership()` (`UPDATE workflow_runs ... WHERE status='running' AND worker_id=:worker_id AND lease_expires_at > now`) before inserting `AgentRun` or `WorkflowEvent` in the same transaction.
5. `FencedCheckpointSaver` wraps `AsyncSqliteSaver` and verifies active lease ownership before `aput()` and `aput_writes()`, raising `LeaseLostError` to abort stale checkpoint writes and preserve the last committed checkpoint.
6. Final status updates (`complete_owned_workflow()`, `fail_owned_workflow()`) require `worker_id == self._worker_id`, `status == 'running'`, and `lease_expires_at > now`, clearing ownership fields upon completion.

## 3. Startup Recovery & Graceful Shutdown

- On `start()`, `WorkflowWorker.recover_on_startup()` queries **only** `list_expired_running()` (`status == 'running'` and `lease_expires_at <= now` or `NULL`). Workflows with a valid, unexpired lease are never touched.
- Expired workflows are reclaimed atomically via `reclaim_expired_workflow()` (conditional on `expected_worker_id` and expired lease):
  - If `cancellation_requested=True`: transitioned to `cancelled`.
  - If a persistent LangGraph checkpoint exists for `thread_id = str(workflow_run_id)`: transitioned to `pending` (`recovery_queued` event) for safe resumption.
  - If no checkpoint exists: marked `failed` with an explicit recovery error so no workflow remains stuck in `running`.
- On `stop()`, polling stops cleanly without discarding persisted `pending` rows in SQLite.

## 4. Limitations

- `WorkflowWorker` uses SQLite-backed polling and `AsyncSqliteSaver` (`projects/adb_checkpoints.sqlite`) in a separate SQLite file from `projects/adb.db`; checkpoint writes and `workflow_runs` updates are fenced by ownership checks rather than a single cross-database 2PC transaction.
- Horizontal multi-host scaling in later cloud phases will replace SQLite polling with a distributed queue and PostgreSQL checkpointer.
