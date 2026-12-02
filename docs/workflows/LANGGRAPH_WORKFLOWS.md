# LangGraph Workflows

## 1. State Graph Structure

`app/workflows/graph.py` compiles a `StateGraph(WorkflowGraphState)` with explicit nodes for all eight canonical agents:

```text
START -> planner -> researcher -> synthesizer -> curator -> validator -> reviewer -> benchmarker -> exporter -> END
                       ^                                      |            |
                       |-------- (revision_count < max) ------+------------+
```

## 2. Conditional Transitions & Safety Rules

- **Clarification Pause:** If `planner` detects missing critical fields (e.g., `target_size` or `description`), the workflow transitions to `waiting_for_input` and halts until a human decision is supplied.
- **Revision Loops:** If `validator` or `reviewer` requests revisions, the graph routes back to `synthesizer` while `revision_count < max_revisions`. Once `max_revisions` is reached, the workflow pauses in `waiting_for_input` for human intervention.
- **Blocking & Failure:** Failed mandatory stages halt downstream stages (`status = "failed"`). Blocking reviewer findings route to `waiting_for_input`.
- **Cancellation:** `check_cancel` is evaluated at node entry; cancellation transitions the workflow to `cancelled`.
- **Checkpointing & Lease Fencing:** Compiled with `FencedCheckpointSaver` wrapping LangGraph's persistent `AsyncSqliteSaver` (`projects/adb_checkpoints.sqlite`) keyed by `thread_id = str(workflow_run_id)`, synchronized with SQLite `workflow_runs` (`worker_id`, `lease_expires_at`, `heartbeat_at`), `agent_runs`, and `workflow_events`. Lease loss immediately cancels the active graph execution task and blocks stale checkpoint writes, preserving the last committed checkpoint for recovery.
