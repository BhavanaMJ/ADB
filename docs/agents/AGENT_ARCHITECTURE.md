# Agent Architecture

## 1. Overview

`app/agents/` implements the eight specialized ADB agents on top of a shared execution contract (`BaseAgent`, `AgentExecutionContext`, `AgentResult`) in `backend/app/agents/base.py`.

## 2. Shared Contract

Every agent:
- Accepts a Pydantic v2 input model and returns `AgentResult[OutputT]` with:
  - `agent_name` (canonical `AgentName` enum)
  - `status` (`AgentExecutionStatus`: `success`, `passed_with_warnings`, `needs_clarification`, `needs_revision`, `blocked`, `failed`, `unsupported`)
  - `input_summary`, `output`, `warnings`, `errors`
  - `started_at`, `completed_at`, `duration_ms`
  - `model_provider`, `model_name`, `prompt_version`, `usage_metadata`
- Wraps execution in `BaseAgent.run()` for standardized timing, logging, exception handling, and validation that `status == "success"` never occurs when `output is None`.

## 3. LLM Gateway & Registry Integration

- Agents requiring LLM inference (`planner`, `researcher`, `synthesizer`, `reviewer`) use `context.model_router` (Phase 1 LLM Gateway) exclusively—no independent provider clients exist inside agents.
- Versioned prompts are loaded from `prompts/{agent_name}/{version}.json` via `PromptRegistry` with required-variable validation.
- Registered dataset schemas (`schemas/`) and templates (`dataset_templates/`) are loaded via `SchemaRegistry` and `TemplateRegistry`.

## 4. Provenance & Grounding Guarantees

- **Synthesizer (`synthesizer`):** Unconditionally forces `origin="synthetic"` on every generated record regardless of model-provided values, enforces `batch_size` (rejecting excess records), and reports `generated_count`, `accepted_count`, `rejected_count`, and `excess_rejected_count`.
- **Researcher (`researcher`):** Restricts returned `sources` to explicitly configured `configured_sources`, rejects unconfigured sources (`rejected_unconfigured_sources`), keeps `license_status="unverified"` without independent legal evidence, and reports `retrieval_performed=False` when retrieval capability is not configured.
- **Deterministic Quality & Export Agents (`curator`, `validator`, `benchmarker`, `exporter`):** Orchestrate reusable domain services (`app/validators/`, `app/benchmarking/`, `app/exporting/`) without LLM calls, preserving provenance, audit trails, and `commercial_ready=false` / `release_ready=false`.
