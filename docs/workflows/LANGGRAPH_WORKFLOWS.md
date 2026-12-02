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
- **Atomic Checkpoint Fencing & Serialized Recovery:** Compiled with `FencedCheckpointSaver` wrapping `AsyncSqliteSaver` (`projects/adb_checkpoints.sqlite`) keyed by `thread_id = str(workflow_run_id)`. Both `aput()` and `aput_writes()` verify `workflow_fences.generation == expected_generation` inside the same `BEGIN IMMEDIATE` SQLite transaction that writes `checkpoints` / `writes`, eliminating TOCTOU races and preserving the last committed checkpoint on `LeaseLostError`. Recovery workers capture the expected generation, acquire `RECOVERING` ownership in `adb.db`, and use `compare_and_advance_fencing_generation()` so stale recovery workers cannot invalidate a newer owner; if a valid recovery owner encounters a generation conflict, it atomically revalidates and extends its `RECOVERING` lease via `verify_and_touch_recovery_ownership()` before re-reading the latest generation and retrying (bounded by `max_generation_retries`), aborting immediately if recovery ownership was lost. Before graph startup, `execute_workflow_run()` validates and extends the execution lease via `verify_and_touch_ownership(..., lease_seconds=...)`.
