# LangGraph Workflows

## 1. State Graph Structure

`app/workflows/graph.py` compiles a `StateGraph(WorkflowGraphState)` integrating the eight canonical agents with Phase 8 Dataset Intelligence stages:

```text
START -> planner -> spec_diagnostics -> researcher -> synthesizer -> curator -> validator -> intelligence_analysis -> reviewer -> benchmarker -> exporter -> END
                       |                                 ^            |                |              |
                       +-- (blocking error -> failed)    +--(rev<max)-+                +-- (opt-in) --+--> targeted_regeneration --(new records)--> curator
```

## 2. Conditional Transitions & Safety Rules

- **Clarification Pause:** If `planner` detects missing critical fields (e.g., `target_size` or `description`), the workflow transitions to `waiting_for_input` and halts until a human decision is supplied.
- **Pre-Generation Specification Diagnostics (`spec_diagnostics`):** Runs `SpecIntelligenceAnalyzer` before `researcher` and `synthesizer`. Blocking specification errors (`valid_for_generation=False`) halt downstream execution (`status = "failed"`). Non-text/tabular modalities skip intelligence cleanly.
- **Revision Loops:** If `validator` or `reviewer` requests revisions, the graph routes back to `synthesizer` while `revision_count < max_revisions`. Once `max_revisions` is reached, the workflow pauses in `waiting_for_input` for human intervention.
- **Automatic Intelligence Analysis (`intelligence_analysis`):** Runs automatically after `validator` passes on eligible text/tabular datasets, persisting a versioned `DatasetIntelligenceReport` to `04_intelligence/` without invoking paid LLMs or embeddings.
- **Explicit Opt-In Targeted Regeneration (`targeted_regeneration`):** Controlled by `enable_targeted_regeneration` (`default=False` on `WorkflowRun`, `WorkflowStartRequest`, and UI). When disabled (default), findings are recorded and execution continues directly to `reviewer`. When explicitly enabled and eligible deficiencies exist (`regeneration_attempts < max_regeneration_attempts`), `TargetedRegenerator` preserves existing accepted records, validates and category-checks new candidates, and routes back through `curator -> validator -> intelligence_analysis` until resolved or the attempt bound is reached.
- **Checkpoint Recovery & Idempotency:** Each `regeneration_attempts` increment and `regeneration_outcomes` entry is persisted in `FencedCheckpointSaver` at node boundaries, and `enable_targeted_regeneration` is re-bound from `WorkflowRun` on recovery so interrupted workflows never duplicate completed regeneration attempts or lose the opt-in decision.
- **Blocking & Failure:** Failed mandatory stages halt downstream stages (`status = "failed"`). Blocking reviewer findings route to `waiting_for_input`.
- **Cancellation:** `check_cancel` is evaluated at node entry; cancellation transitions the workflow to `cancelled`.
- **Atomic Checkpoint Fencing & Serialized Recovery:** Compiled with `FencedCheckpointSaver` wrapping `AsyncSqliteSaver` (`projects/adb_checkpoints.sqlite`) keyed by `thread_id = str(workflow_run_id)`. Both `aput()` and `aput_writes()` verify `workflow_fences.generation == expected_generation` inside the same `BEGIN IMMEDIATE` SQLite transaction that writes `checkpoints` / `writes`, eliminating TOCTOU races and preserving the last committed checkpoint on `LeaseLostError`. Recovery workers capture the expected generation, acquire `RECOVERING` ownership in `adb.db`, and use `compare_and_advance_fencing_generation()` so stale recovery workers cannot invalidate a newer owner; if a valid recovery owner encounters a generation conflict, it atomically revalidates and extends its `RECOVERING` lease via `verify_and_touch_recovery_ownership()` before re-reading the latest generation and retrying (bounded by `max_generation_retries`), aborting immediately if recovery ownership was lost. Before graph startup, `execute_workflow_run()` validates and extends the execution lease via `verify_and_touch_ownership(..., lease_seconds=...)`.
