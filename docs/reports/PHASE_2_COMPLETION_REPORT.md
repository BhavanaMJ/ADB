# Phase 2 Completion Report — ADB (Autonomous Dataset Builder)

**Date:** 2026-12-02  
**Phase:** Phase 2 — Agent Implementations & LangGraph Orchestration  
**Branch:** `feature/phase-2-agent-orchestration`  
**Status:** Complete (all verification checks and live smoke tests passed)

---

## 1. Summary of Architecture Implemented

Phase 2 transforms ADB into an agent-orchestrated dataset production system while preserving all Phase 1 database, storage, and LLM Gateway safeguards:
- **Registries (`app/registries/`):** Versioned `PromptRegistry` (`prompts/`), `SchemaRegistry` (`schemas/`), and `TemplateRegistry` (`dataset_templates/`).
- **Eight Canonical Agents (`app/agents/`):** Standardized `BaseAgent` / `AgentResult` contract using Phase 1 `ModelRouter` (no independent provider clients) with `PAID_API_ENABLED=false` and `OPENROUTER_FREE_ONLY=true`.
- **LangGraph Orchestration (`app/workflows/`):** Typed `WorkflowGraphState` and compiled `StateGraph` with conditional transitions, bounded revision loops, clarification pauses, and cancellation support.
- **Background Worker (`worker/runner.py`):** Async `WorkflowWorker` executing workflows outside the HTTP request lifecycle with duplicate-job protection and SQLite persistence.
- **Workflow & Registry APIs (`app/api/workflows.py`):** Endpoints for agents, templates, schemas, workflow start/status/agents/cancel/decision.
- **Frontend (`frontend/src/`):** Added `AgentRegistryPanel` and `WorkflowPanel` to the existing React dashboard.

---

## 2. The Eight Agents

1. `planner` — Converts dataset specifications into structured plans; pauses with `needs_clarification` if critical details (`description`, `target_size`) are missing.
2. `researcher` — Evaluates configured sources and documents provenance and licensing gaps without fabricating URLs or legal claims.
3. `synthesizer` — Generates candidate dataset batches conforming to the active schema (`origin="synthetic"`).
4. `curator` — Normalizes whitespace, assigns stable `record_id`s, flags exact duplicates, and logs an audit trail without deleting records.
5. `validator` — Deterministically validates records against `SchemaRegistry` with record-level findings and summary counts.
6. `reviewer` — Independently assesses quality, alignment, bias, and licensing concerns (`passed`, `passed_with_warnings`, `needs_revision`, `blocked`).
7. `benchmarker` — Prepares Phase 2 evaluation handoff metadata; returns `unsupported` for Phase 3 benchmark methods without fabricating scores.
8. `exporter` — Verifies blocking prerequisites and writes `07_packaging/export_handoff_manifest.json` (`commercial_ready=false`).

---

## 3. LangGraph Workflow Structure

`START -> planner -> researcher -> synthesizer -> curator -> validator -> reviewer -> benchmarker -> exporter -> END`
- Conditional transitions pause at `waiting_for_input` on `planner` clarification or `reviewer` blocking findings.
- `validator` failures and `reviewer` `needs_revision` route back to `synthesizer` up to `max_revisions`, then pause in `waiting_for_input`.
- Cancellation is checked at node entry and transitions cleanly to `cancelled`.

---

## 4. Background Worker Architecture

`WorkflowWorker` runs a SQLite-backed polling loop started/stopped in FastAPI `lifespan`, claims `PENDING` workflows atomically with `worker_id` and `lease_expires_at`, renews leases periodically during execution, protects active unexpired workflows during startup recovery, persists `AgentRun` and `WorkflowEvent` records via callbacks, and performs ownership-conditional final updates.

---

## 5. Database Models & Migrations Added

- Models: `WorkflowRun` (`workflow_runs` with `worker_id`, `lease_expires_at`, `heartbeat_at`), `AgentRun` (`agent_runs`), `WorkflowEvent` (`workflow_events`) with `WorkflowStatus` enum and `ON DELETE CASCADE` foreign keys.
- Alembic Migrations: `2272c9b78965_add_workflow_orchestration_tables.py`, `fe8f8eb594e1_add_worker_lease_fields_to_workflow_runs.py`, and `c418ce68a871_add_recovering_workflow_status.py` (verified fresh `upgrade head`, `downgrade -1`, `downgrade base`, and `upgrade head`).

---

## 6. New API Endpoints (`/api/v1`)

- `GET /agents`, `GET /templates`, `GET /schemas`
- `POST /projects/{project_id}/workflows` (`202 Accepted`), `GET /projects/{project_id}/workflows`
- `GET /workflows/{workflow_run_id}`, `GET /workflows/{workflow_run_id}/agents`
- `POST /workflows/{workflow_run_id}/cancel`, `POST /workflows/{workflow_run_id}/decision`

---

## 7. Frontend Changes

Added `AgentRegistryPanel.tsx` and `WorkflowPanel.tsx` plus typed client methods in `src/api/client.ts` and `src/types/api.ts`, integrated into `src/App.tsx`.

---

## 8. Prompt / Schema / Template Registry Integration

- `prompts/{agent_name}/v1.json` for all 8 agents.
- `schemas/{qa-pairs,instruction-tuning,classification}.v1.json`.
- `dataset_templates/{qa-pairs,instruction-tuning,classification}.json`.

---

## 9. Verification Results (Final)

Executed `./scripts/verify.sh` — all 6 stages passed:
- `ruff check app worker tests`: `All checks passed!`
- `mypy app worker` (strict): `Success: no issues found in 80 source files`
- `pytest -v`: **42 passed**
- `npm run lint` (`eslint .`): Passed (0 errors)
- `npm test` (`vitest run`): `Test Files 1 passed (1)`, `Tests 3 passed (3)`
- `npm run build` (`tsc -b && vite build`): Passed

---

## 10. Live Smoke-Test Results

Started `uvicorn app.main:app` and `vite` against an isolated temp SQLite DB upgraded with `alembic upgrade head`:
- `GET /api/v1/agents` -> all 8 canonical agents
- `GET /api/v1/templates` & `/schemas` -> `['classification', 'instruction-tuning', 'qa-pairs']`
- `POST /api/v1/projects/{id}/workflows` (`202`) -> `planner` paused at `waiting_for_input` due to missing `target_size`
- `POST /api/v1/workflows/{id}/cancel` (`200`) -> `cancelled`
- Frontend `http://127.0.0.1:5173/` -> `HTTP 200`

---

## 11. Known Limitations & Deferred Phase 3 Work

- Full validation/deduplication engine, benchmarking execution/dashboards, dataset card generation, and JSONL/Parquet/Hugging Face export pipelines are deferred to Phase 3.
- `UsageTracker` remains in-memory; `PAID_API_ENABLED` remains `false` by default.

---

## 12. Independent Review Corrections (Post-4eefe68)

### Corrections Implemented
1. **Durable Workflow Execution & Recovery (`worker/runner.py`, `app/database/repositories/workflow_repository.py`, `app/workflows/graph.py`):**
   - Replaced in-memory `asyncio.Queue`, `_active_ids`, and `MemorySaver` with SQLite-backed polling, atomic conditional `claim_pending_workflow()`, and LangGraph `AsyncSqliteSaver` (`projects/adb_checkpoints.sqlite`, `thread_id = str(workflow_run_id)`).
   - Implemented `recover_on_startup()` to re-queue checkpointed interrupted `RUNNING` workflows as `PENDING` and mark uncheckpointed interrupted workflows as `FAILED`.
   - Made synthesizer batch filenames deterministic (`batch-rev-{revision_count}.json`) for idempotent recovery.
2. **Synthetic Provenance Enforcement (`app/agents/synthesizer/agent.py`):**
   - Forced `record["origin"] = "synthetic"` unconditionally, enforced `batch_size` (rejecting excess records), and exposed `generated_count`, `accepted_count`, `rejected_count`, and `excess_rejected_count`.
3. **Researcher Source Grounding (`app/agents/researcher/agent.py`, `prompts/researcher/v1.json`):**
   - Rejected unconfigured sources (`rejected_unconfigured_sources`), forced `license_status="unverified"` and `retrieval_status="not_retrieved"`, and set `retrieval_performed=False` when retrieval is unconfigured.
4. **Clarification/Resume Validation (`app/services/workflow_service.py`):**
   - Validated non-empty `decision` payloads and canonical `resume_from_stage` values; preserved prior checkpointed state across pause/resume.

### Updated Verification Results
- `ruff check app worker tests`: `All checks passed!`
- `mypy app worker` (strict): `Success: no issues found in 80 source files`
- `pytest -v`: **43 passed**
- `npm run lint` (`eslint .`): Passed (0 errors)
- `npm test` (`vitest run`): **3 passed**
- `npm run build` (`tsc -b && vite build`): Passed

---

## 13. Final Worker Recovery, Coordination & Checkpoint Fencing

- Added `worker_id`, `lease_expires_at`, `heartbeat_at`, and `RECOVERING` status (`fe8f8eb594e1`, `c418ce68a871`).
- Implemented serialized recovery ownership (`get_fencing_generation` -> `claim_for_recovery` -> `compare_and_advance_fencing_generation` -> `finalize_recovery`) so stale recovery workers cannot advance generations or overwrite active executions.
- Added `verify_and_touch_recovery_ownership()` and bounded generation conflict retry (`max_generation_retries=3`) in `recover_candidate()` so a valid recovery owner that encounters a stale worker's generation bump revalidates and extends its `RECOVERING` lease, re-reads the latest generation, and completes recovery rather than leaving the workflow stranded in `RECOVERING`, while aborting immediately if recovery ownership was lost.
- Made `finalize_recovery()` atomically honor live `WorkflowRun.cancellation_requested` via SQL `CASE`, transitioning cancelled runs to `CANCELLED` with `completed_at` and emitting `workflow_cancelled`.
- Validated and extended unexpired lease ownership via `verify_and_touch_ownership(..., lease_seconds=...)` before starting graph execution or advancing generations in `execute_workflow_run()`.
- Implemented atomic `workflow_fences` generation verification inside `FencedCheckpointSaver.aput()` and `aput_writes()` (`BEGIN IMMEDIATE` transaction in `adb_checkpoints.sqlite`), immediate `lease_lost_event` cancellation, and atomic DB callback fencing (`add_agent_run_if_owned`, `add_event_if_owned`).
- Verified via `test_two_worker_active_lease_protection_and_ownership_fencing`, `test_active_execution_lease_loss_cancels_graph_and_fences_callbacks`, `test_atomic_checkpoint_fencing_toctou_race_and_crash_recovery`, `test_serialized_recovery_ownership_crash_boundaries_and_expired_start`, `test_stale_recovery_fencing_authoritative_cancellation_and_startup_lease_extension`, and `test_recovery_generation_conflict_retry_and_lease_loss_abort`.
