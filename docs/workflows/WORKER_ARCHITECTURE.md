# Background Worker Architecture

## 1. Overview

`backend/worker/runner.py` implements `WorkflowWorker`, a durable async background worker backed by SQLite job claiming, lease-based ownership, periodic lease renewal, and LangGraph's persistent `AsyncSqliteSaver` checkpointer.

## 2. Ownership, Leases & Atomic Claiming

1. Every `WorkflowWorker` instance has a unique `worker_id` (e.g., `worker-<hex>`).
2. `WorkflowRepository.claim_pending_workflow()` atomically transitions a `PENDING` workflow to `RUNNING`, assigns `worker_id`, sets `lease_expires_at = now + lease_duration_seconds` (default `60s`), and sets `heartbeat_at = now`. Two workers cannot claim the same workflow concurrently.
3. While executing a workflow, `_lease_renewal_loop()` periodically calls `renew_lease()` (`WHERE id = :id AND status = 'running' AND worker_id = :worker_id AND lease_expires_at > now`). If renewal returns `False` or fails, `lease_lost_event` is set immediately, and `execute_workflow_run()` (`asyncio.wait({graph_task, lease_wait_task}, FIRST_COMPLETED)`) cancels `graph_task` and exits without calling finalization.
4. Persistence callbacks (`add_agent_run_if_owned()`, `add_event_if_owned()`) acquire a SQLite write lock via `verify_and_touch_ownership()` (`UPDATE workflow_runs ... WHERE status='running' AND worker_id=:worker_id AND lease_expires_at > now`) before inserting `AgentRun` or `WorkflowEvent` in the same transaction.
5. `FencedCheckpointSaver` enforces **atomic** checkpoint fencing inside `adb_checkpoints.sqlite` using a `workflow_fences(thread_id TEXT PRIMARY KEY, generation INTEGER NOT NULL)` table:
   - Before executing a workflow, `advance_fencing_generation()` atomically increments `generation` in `BEGIN IMMEDIATE`.
   - Both `aput()` and `aput_writes()` execute `BEGIN IMMEDIATE`, verify `workflow_fences.generation == expected_generation`, and write to `checkpoints` / `writes` **in the exact same SQLite transaction**. Stale generations raise `LeaseLostError` and roll back without modifying the last committed checkpoint.
6. Final status updates (`complete_owned_workflow()`, `fail_owned_workflow()`) require `worker_id == self._worker_id`, `status == 'running'`, and `lease_expires_at > now`, clearing ownership fields upon completion.

## 3. Serialized Recovery Ownership & Crash Boundaries

- On `start()`, `WorkflowWorker.recover_on_startup()` queries `list_expired_running()` (`status IN ('running', 'recovering')` and `lease_expires_at <= now` or `NULL`). Workflows with a valid, unexpired lease are never touched.
- Recovery strictly follows this serialized ownership protocol:
  1. **Capture Expected Generation (`adb_checkpoints.sqlite`):** Read `expected_gen = get_fencing_generation(thread_id)` before claiming recovery ownership.
  2. **Acquire Recovery Ownership (`adb.db`):** Atomically transition `RUNNING`/`RECOVERING` (with matching observed status/owner and expired lease) to `status='recovering'`, `worker_id=recovery_worker_id`, and a recovery `lease_expires_at` via `claim_for_recovery()`.
  3. **Compare-and-Advance Fencing Generation (`adb_checkpoints.sqlite`):** Only the holder of `RECOVERING` ownership calls `compare_and_advance_fencing_generation(thread_id, expected_generation=expected_gen)` inside `BEGIN IMMEDIATE`. If another worker already advanced the generation (`LeaseLostError`), the worker does not blindly retry or immediately strand a valid recovery: it calls `verify_and_touch_recovery_ownership(..., recovery_worker_id=..., recovery_lease_seconds=...)` to atomically verify and extend its `RECOVERING` lease. If recovery ownership was lost or expired, recovery aborts immediately without modifying generations; if ownership is still valid, it re-reads `get_fencing_generation()` and retries `compare_and_advance_fencing_generation()` (bounded by `max_generation_retries=3`).
  4. **Authoritative Cancellation & Finalization (`adb.db`):** Conditionally transition `status='recovering'` via `finalize_recovery()`, which uses an atomic SQL `CASE` on live `WorkflowRun.cancellation_requested` so cancellation requested during recovery always finalizes as `CANCELLED` (with `completed_at` set) rather than `PENDING`.
- **Execution-Start Validation & Renewal:** Before `execute_workflow_run()` advances `workflow_fences` or starts `renew_task` / `graph_task`, it calls `verify_and_touch_ownership(..., lease_seconds=self._lease_duration)` in SQLite, atomically verifying an unexpired `RUNNING` lease and extending `lease_expires_at` to a fresh `now + lease_duration`.

## 4. Limitations

- `WorkflowWorker` uses SQLite-backed polling and `AsyncSqliteSaver` (`projects/adb_checkpoints.sqlite`) in a separate SQLite file from `projects/adb.db`; checkpoint writes and `workflow_runs` updates are fenced by ownership checks rather than a single cross-database 2PC transaction.
- On owned workflow completion, `WorkflowWorker` invokes `ArtifactService.sync_workflow_artifacts()` to idempotently register workflow-scoped artifacts under `workflows/{workflow_id}/` in `dataset_artifacts` without altering other workflows' artifacts.
- Horizontal multi-host scaling in later cloud phases will replace SQLite polling with a distributed queue and PostgreSQL checkpointer.
