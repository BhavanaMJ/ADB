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
  1. **Acquire Recovery Ownership (`adb.db`):** Atomically transition `RUNNING`/`RECOVERING` (with matching observed status/owner and expired lease) to `status='recovering'`, `worker_id=recovery_worker_id`, and a recovery `lease_expires_at` via `claim_for_recovery()`. A stale recovery worker fails this conditional update and exits without touching `workflow_fences`.
  2. **Advance Fencing Generation (`adb_checkpoints.sqlite`):** Only the holder of `RECOVERING` ownership calls `advance_fencing_generation(thread_id)`.
  3. **Finalize Recovery (`adb.db`):** Conditionally transition `status='recovering'` (only if `worker_id == recovery_worker_id` and recovery lease is unexpired) to `pending`, `failed`, or `cancelled` via `finalize_recovery()`.
- **Crash Boundaries:**
  - *Before `claim_for_recovery()`:* Row remains expired `RUNNING`; next recovery worker claims it.
  - *After `claim_for_recovery()`, before `advance_fencing_generation()`:* Row is `RECOVERING` (cannot be claimed for normal `PENDING` execution); after recovery lease expiry, another recovery worker claims it.
  - *After `advance_fencing_generation()`, before `finalize_recovery()`:* Old execution generation is already revoked; after recovery lease expiry, another recovery worker advances generation again and finalizes cleanly.
- **Execution-Start Validation:** Before `execute_workflow_run()` advances `workflow_fences` or starts `renew_task` / `graph_task`, it calls `verify_and_touch_ownership()` in SQLite (`status='running'`, `worker_id == self._worker_id`, `lease_expires_at > now`), aborting immediately if ownership is invalid or expired.

## 4. Limitations

- `WorkflowWorker` uses SQLite-backed polling and `AsyncSqliteSaver` (`projects/adb_checkpoints.sqlite`) in a separate SQLite file from `projects/adb.db`; checkpoint writes and `workflow_runs` updates are fenced by ownership checks rather than a single cross-database 2PC transaction.
- Horizontal multi-host scaling in later cloud phases will replace SQLite polling with a distributed queue and PostgreSQL checkpointer.
