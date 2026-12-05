"""LangGraph multi-agent workflow orchestration for ADB."""

import json
import math
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from pydantic import BaseModel

from app.agents import (
    AgentExecutionContext,
    AgentExecutionStatus,
    AgentName,
    AgentResult,
)
from app.agents.benchmarker.agent import BenchmarkerAgent, BenchmarkerInput
from app.agents.curator.agent import CuratorAgent, CuratorInput
from app.agents.exporter.agent import ExporterAgent, ExporterInput
from app.agents.planner.agent import PlannerAgent, PlannerInput
from app.agents.researcher.agent import ResearcherAgent, ResearcherInput
from app.agents.reviewer.agent import ReviewerAgent, ReviewerInput
from app.agents.synthesizer.agent import SynthesizerAgent, SynthesizerInput
from app.agents.validator.agent import ValidatorAgent, ValidatorInput
from app.benchmarking import SplitConfig
from app.core.config import get_settings
from app.database.models.dataset_spec import DatasetSpecification
from app.exporting import ExportFormat
from app.intelligence import (
    DatasetIntelligenceReport,
    DatasetIntelligenceService,
    RegenerationAttemptRecord,
    RegenerationOutcome,
    TargetedRegenerationRequest,
    TargetedRegenerator,
    UnsupportedModalityError,
    build_inline_schema_definition,
    extract_expected_categories,
    resolve_category_field,
)
from app.registries import DatasetSchemaDefinition, SchemaRegistry
from app.storage import (
    FileAlreadyExistsError,
    FileNotFoundStorageError,
    workflow_artifact_prefix,
)
from app.validators import DeduplicationConfig, DuplicateDetector, SchemaValidator
from app.workflows.state import WorkflowGraphState

AgentCallback = Callable[[AgentResult[Any], int, int], None]
TransitionCallback = Callable[[str, str, str], None]
CancelCheckCallback = Callable[[], bool]


def _append_transition(
    state: WorkflowGraphState,
    from_stage: str,
    to_stage: str,
    reason: str,
) -> list[dict[str, Any]]:
    transitions = list(state.get("transitions") or [])
    transitions.append({"from": from_stage, "to": to_stage, "reason": reason})
    return transitions


def _is_cancelled(state: WorkflowGraphState, check_cancel: CancelCheckCallback | None) -> bool:
    if state.get("cancellation_requested"):
        return True
    return bool(check_cancel is not None and check_cancel())


def _spec_from_state(state: WorkflowGraphState) -> DatasetSpecification:
    """Build an in-memory DatasetSpecification view from workflow state without DB mutation."""
    raw_spec_id = state.get("specification_id")
    raw_proj_id = state.get("project_id")
    try:
        spec_uuid = uuid.UUID(str(raw_spec_id)) if raw_spec_id else uuid.uuid4()
    except ValueError:
        spec_uuid = uuid.uuid4()
    try:
        proj_uuid = uuid.UUID(str(raw_proj_id)) if raw_proj_id else uuid.uuid4()
    except ValueError:
        proj_uuid = uuid.uuid4()

    target_size = state.get("target_size")
    human_dec = state.get("human_decision")
    if target_size is None and isinstance(human_dec, dict):
        dec_ts = human_dec.get("target_size")
        if isinstance(dec_ts, int):
            target_size = dec_ts

    schema_def = dict(state.get("spec_schema_definition") or {})
    if not schema_def and state.get("schema_id"):
        schema_def = {
            "schema_id": state["schema_id"],
            "schema_version": state.get("schema_version", "v1"),
        }

    return DatasetSpecification(
        id=spec_uuid,
        project_id=proj_uuid,
        version=1,
        dataset_name=state["dataset_name"],
        dataset_type=state["dataset_type"],
        description=state.get("description") or "",
        target_size=target_size,
        schema_definition=schema_def,
        taxonomy=dict(state.get("spec_taxonomy") or {}),
        language_requirements=dict(state.get("spec_language_requirements") or {}),
        quality_requirements=dict(state.get("spec_quality_requirements") or {}),
        acceptance_criteria=dict(state.get("spec_acceptance_criteria") or {}),
    )


def _resolve_active_schema(
    spec: DatasetSpecification,
    schema_registry: SchemaRegistry | None,
) -> DatasetSchemaDefinition | None:
    schema_id = str((spec.schema_definition or {}).get("schema_id") or "").strip()
    schema_version = str((spec.schema_definition or {}).get("schema_version") or "v1")
    if schema_id:
        if schema_registry is None:
            return None
        try:
            return schema_registry.load_schema(schema_id, version=schema_version)
        except Exception:
            return None
    return build_inline_schema_definition(spec)


def _resolve_actionable_target_categories(
    spec: DatasetSpecification,
    report: DatasetIntelligenceReport,
    schema_registry: SchemaRegistry | None,
) -> list[str]:
    """Return only explicit taxonomy categories backed by a resolvable schema category field."""
    expected_set = set(extract_expected_categories(spec))
    if not expected_set:
        return []
    candidates = list(
        dict.fromkeys(
            list(report.coverage_analysis.missing_categories)
            + list(report.coverage_analysis.underrepresented_categories)
        )
    )
    filtered = [c for c in candidates if c in expected_set]
    if not filtered:
        return []
    active_schema = _resolve_active_schema(spec, schema_registry)
    if active_schema is None:
        return []
    if resolve_category_field(spec, active_schema) is None:
        return []
    return filtered


def build_dataset_workflow_graph(
    *,
    context: AgentExecutionContext,
    on_agent_result: AgentCallback | None = None,
    on_transition: TransitionCallback | None = None,
    check_cancel: CancelCheckCallback | None = None,
    checkpointer: BaseCheckpointSaver[Any] | None = None,
) -> CompiledStateGraph[WorkflowGraphState, None, WorkflowGraphState, WorkflowGraphState]:
    """Build and compile the eight-agent LangGraph StateGraph."""
    planner = PlannerAgent()
    researcher = ResearcherAgent()
    synthesizer = SynthesizerAgent()
    curator = CuratorAgent()
    validator = ValidatorAgent()
    reviewer = ReviewerAgent()
    benchmarker = BenchmarkerAgent()
    exporter = ExporterAgent()

    def _record_transition(
        state: WorkflowGraphState,
        from_stage: str,
        to_stage: str,
        reason: str,
    ) -> list[dict[str, Any]]:
        if on_transition is not None:
            on_transition(from_stage, to_stage, reason)
        return _append_transition(state, from_stage, to_stage, reason)

    async def _run_with_retry(
        agent: Any,
        agent_input: BaseModel,
        stage_order: int,
        max_retries: int,
    ) -> AgentResult[Any]:
        attempt = 1
        result: AgentResult[Any] = await agent.run(agent_input, context)
        if on_agent_result is not None:
            on_agent_result(result, stage_order, attempt)

        while (
            result.status == AgentExecutionStatus.FAILED
            and result.retryable
            and attempt <= max_retries
        ):
            attempt += 1
            result = await agent.run(agent_input, context)
            if on_agent_result is not None:
                on_agent_result(result, stage_order, attempt)
        return result

    async def planner_node(state: WorkflowGraphState) -> dict[str, Any]:
        if _is_cancelled(state, check_cancel):
            return {"status": "cancelled", "current_stage": AgentName.PLANNER.value}

        res = await _run_with_retry(
            planner,
            PlannerInput(
                project_name=state["project_name"],
                dataset_name=state["dataset_name"],
                dataset_type=state["dataset_type"],
                description=state.get("description", ""),
                target_size=state.get("target_size"),
                schema_id=state.get("schema_id"),
                schema_version=state.get("schema_version", "v1"),
                template_id=state.get("template_id"),
                human_clarification=state.get("human_decision"),
            ),
            1,
            state.get("max_retries", 1),
        )
        warnings = list(state.get("warnings") or []) + res.warnings
        errors = list(state.get("errors") or []) + res.errors

        if res.status == AgentExecutionStatus.NEEDS_CLARIFICATION:
            questions = res.output.clarification_questions if res.output else []
            return {
                "status": "waiting_for_input",
                "current_stage": AgentName.PLANNER.value,
                "clarification_request": {
                    "stage": AgentName.PLANNER.value,
                    "questions": questions,
                },
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state, AgentName.PLANNER.value, "waiting_for_input", "clarification_required"
                ),
            }

        if res.status == AgentExecutionStatus.FAILED or res.output is None:
            return {
                "status": "failed",
                "current_stage": AgentName.PLANNER.value,
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state, AgentName.PLANNER.value, "failed", "planner_failed"
                ),
            }

        plan_dict = res.output.model_dump()
        schema_id = (
            state.get("schema_id") or res.output.recommended_schema_id or state["dataset_type"]
        )
        return {
            "status": "running",
            "current_stage": AgentName.PLANNER.value,
            "plan": plan_dict,
            "schema_id": schema_id,
            "schema_version": res.output.recommended_schema_version,
            "clarification_request": None,
            "warnings": warnings,
            "errors": errors,
            "transitions": _record_transition(
                state, AgentName.PLANNER.value, "spec_diagnostics", "plan_ready"
            ),
        }

    async def spec_diagnostics_node(state: WorkflowGraphState) -> dict[str, Any]:
        if _is_cancelled(state, check_cancel):
            return {"status": "cancelled", "current_stage": "spec_diagnostics"}

        spec = _spec_from_state(state)
        schema_def = _resolve_active_schema(spec, context.schema_registry)
        intel_service = DatasetIntelligenceService(
            settings=get_settings(),
            storage=context.storage_service,
        )

        warnings = list(state.get("warnings") or [])
        errors = list(state.get("errors") or [])
        try:
            diag = intel_service.run_spec_diagnostics_for_spec(spec=spec, schema=schema_def)
        except UnsupportedModalityError:
            return {
                "status": "running",
                "current_stage": "spec_diagnostics",
                "spec_diagnostics_result": {
                    "specification_id": str(spec.id),
                    "dataset_type": spec.dataset_type,
                    "valid_for_generation": True,
                    "skipped": True,
                },
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state,
                    "spec_diagnostics",
                    AgentName.RESEARCHER.value,
                    "spec_diagnostics_skipped_modality",
                ),
            }

        diag_dict = diag.model_dump()
        for f in diag.findings:
            if f.severity == "warning":
                warnings.append(f"[spec_diagnostics] {f.title}: {f.description}")

        if not diag.valid_for_generation:
            blocking_msgs = [
                f"[spec_diagnostics] {f.title}: {f.description}"
                for f in diag.findings
                if f.severity == "error"
            ]
            errors.extend(blocking_msgs)
            return {
                "status": "failed",
                "current_stage": "spec_diagnostics",
                "spec_diagnostics_result": diag_dict,
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state, "spec_diagnostics", "failed", "spec_diagnostics_blocked"
                ),
            }

        return {
            "status": "running",
            "current_stage": "spec_diagnostics",
            "spec_diagnostics_result": diag_dict,
            "warnings": warnings,
            "errors": errors,
            "transitions": _record_transition(
                state, "spec_diagnostics", AgentName.RESEARCHER.value, "spec_diagnostics_passed"
            ),
        }

    async def researcher_node(state: WorkflowGraphState) -> dict[str, Any]:
        if _is_cancelled(state, check_cancel):
            return {"status": "cancelled", "current_stage": AgentName.RESEARCHER.value}

        res = await _run_with_retry(
            researcher,
            ResearcherInput(
                dataset_name=state["dataset_name"],
                dataset_type=state["dataset_type"],
                description=state.get("description") or "Dataset research",
                configured_sources=list(state.get("configured_sources") or []),
                acquired_sources=list(state.get("acquired_sources") or []),
            ),
            2,
            state.get("max_retries", 1),
        )
        warnings = list(state.get("warnings") or []) + res.warnings
        errors = list(state.get("errors") or []) + res.errors

        if res.status == AgentExecutionStatus.FAILED or res.output is None:
            return {
                "status": "failed",
                "current_stage": AgentName.RESEARCHER.value,
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state, AgentName.RESEARCHER.value, "failed", "researcher_failed"
                ),
            }

        return {
            "status": "running",
            "current_stage": AgentName.RESEARCHER.value,
            "research": res.output.model_dump(),
            "warnings": warnings,
            "errors": errors,
            "transitions": _record_transition(
                state, AgentName.RESEARCHER.value, AgentName.SYNTHESIZER.value, "research_complete"
            ),
        }

    async def synthesizer_node(state: WorkflowGraphState) -> dict[str, Any]:
        if _is_cancelled(state, check_cancel):
            return {"status": "cancelled", "current_stage": AgentName.SYNTHESIZER.value}

        feedback: list[str] = []
        if state.get("validation_result") and not state["validation_result"].get("passed", True):  # type: ignore[union-attr]
            feedback.append("Fix structural schema errors from previous validation.")
        if state.get("review_result"):
            feedback.append("Address reviewer findings from previous pass.")

        rev = state.get("revision_count", 0)
        configured_batch_size = max(1, min(50, int(state.get("batch_size") or 5)))
        raw_target = state.get("target_size")
        target_size = (
            int(raw_target)
            if isinstance(raw_target, int) and raw_target > 0
            else configured_batch_size
        )
        min_batches = math.ceil(target_size / configured_batch_size)
        max_iterations = min(100, max(min_batches * 3, min_batches + 2))

        schema_id = state.get("schema_id") or state["dataset_type"]
        schema_version = state.get("schema_version", "v1")
        active_schema: DatasetSchemaDefinition | None = None
        if context.schema_registry is not None:
            try:
                active_schema = context.schema_registry.load_schema(
                    schema_id, version=schema_version
                )
            except Exception:
                active_schema = None

        schema_validator = SchemaValidator()
        dedup_detector = DuplicateDetector()
        settings = get_settings()
        dedup_cfg = DeduplicationConfig(
            enabled=settings.deduplication_enabled,
            near_duplicate_enabled=settings.near_duplicate_enabled,
            near_duplicate_threshold=settings.near_duplicate_threshold,
        )

        accumulated: list[dict[str, Any]] = []
        warnings = list(state.get("warnings") or [])
        errors = list(state.get("errors") or [])
        prefix = workflow_artifact_prefix(state.get("workflow_run_id"))
        storage = context.storage_service
        slug = state.get("project_slug")
        zero_progress_streak = 0
        batches_executed = 0
        last_failed = False

        for batch_idx in range(max_iterations):
            if _is_cancelled(state, check_cancel):
                return {
                    "status": "cancelled",
                    "current_stage": AgentName.SYNTHESIZER.value,
                    "candidate_records": accumulated,
                    "warnings": warnings,
                    "errors": errors,
                }

            remaining = target_size - len(accumulated)
            if remaining <= 0:
                break

            req_batch_size = min(configured_batch_size, remaining)
            batch_id = f"batch-rev-{rev}-b{batch_idx}"
            batch_rel_path = f"{prefix}03_generation/batches/{batch_id}.json"

            def _fail_batch_cache(reason_msg: str) -> dict[str, Any]:
                errors.append(reason_msg)
                return {
                    "status": "failed",
                    "current_stage": AgentName.SYNTHESIZER.value,
                    "candidate_records": accumulated,
                    "warnings": warnings,
                    "errors": errors,
                    "transitions": _record_transition(
                        state,
                        AgentName.SYNTHESIZER.value,
                        "failed",
                        "batch_cache_corrupt_or_unreadable",
                    ),
                }

            batch_records: list[dict[str, Any]] | None = None
            if storage is not None and slug:
                try:
                    raw_cached = storage.read_file(slug, batch_rel_path)
                except FileNotFoundStorageError:
                    batch_records = None
                except Exception as exc:
                    return _fail_batch_cache(
                        f"Failed to read cached generation batch {batch_rel_path!r} "
                        f"({type(exc).__name__}: {exc}); failing closed without overwriting "
                        "or re-invoking synthesizer."
                    )
                else:
                    try:
                        parsed_cached = json.loads(raw_cached.decode("utf-8"))
                    except Exception as exc:
                        return _fail_batch_cache(
                            f"Corrupted cached generation batch JSON in {batch_rel_path!r} "
                            f"({type(exc).__name__}: {exc}); failing closed without "
                            "overwriting or re-invoking synthesizer."
                        )
                    if not isinstance(parsed_cached, list) or any(
                        not isinstance(item, dict) for item in parsed_cached
                    ):
                        return _fail_batch_cache(
                            f"Invalid cached generation batch structure in {batch_rel_path!r} "
                            "(expected JSON array of objects); failing closed without "
                            "overwriting or re-invoking synthesizer."
                        )
                    batch_records = parsed_cached

            if batch_records is None:
                res = await _run_with_retry(
                    synthesizer,
                    SynthesizerInput(
                        dataset_name=state["dataset_name"],
                        dataset_type=state["dataset_type"],
                        description=state.get("description") or "Dataset synthesis",
                        schema_id=schema_id,
                        schema_version=schema_version,
                        batch_size=req_batch_size,
                        batch_id=batch_id,
                        revision_feedback=feedback,
                        acquired_examples=list(state.get("acquired_sources") or []),
                    ),
                    3,
                    state.get("max_retries", 1),
                )
                warnings.extend(res.warnings)
                errors.extend(res.errors)

                if res.status == AgentExecutionStatus.FAILED or res.output is None:
                    last_failed = True
                    if not accumulated:
                        return {
                            "status": "failed",
                            "current_stage": AgentName.SYNTHESIZER.value,
                            "warnings": warnings,
                            "errors": errors,
                            "transitions": _record_transition(
                                state, AgentName.SYNTHESIZER.value, "failed", "synthesizer_failed"
                            ),
                        }
                    break

                batch_records = list(res.output.records)
                if storage is not None and slug:
                    try:
                        storage.save_file(
                            slug,
                            batch_rel_path,
                            json.dumps(batch_records, indent=2),
                            overwrite=False,
                        )
                    except FileAlreadyExistsError:
                        return _fail_batch_cache(
                            f"Concurrent batch artifact {batch_rel_path!r} already exists; "
                            "failing closed without overwriting."
                        )

            batches_executed += 1

            # Filter out schema/taxonomy-invalid records so they do not count toward target_size
            valid_batch: list[dict[str, Any]]
            if active_schema is not None and batch_records:
                _, invalid_indices = schema_validator.validate(
                    active_schema,
                    batch_records,
                    taxonomy=state.get("spec_taxonomy") or None,
                )
                valid_batch = [
                    r for idx, r in enumerate(batch_records) if idx not in invalid_indices
                ]
            else:
                valid_batch = list(batch_records)

            # Deduplicate against already accumulated records
            added_this_batch = 0
            if valid_batch:
                combined_dedup = dedup_detector.run(accumulated + valid_batch, config=dedup_cfg)
                unique_combined = combined_dedup.accepted_records
                # unique_combined preserves order; new items are those beyond len(accumulated)
                # (when accumulated itself was already deduplicated)
                new_unique = unique_combined[len(accumulated) :]
                if new_unique:
                    to_add = new_unique[:remaining]
                    accumulated.extend(to_add)
                    added_this_batch = len(to_add)

            if added_this_batch == 0:
                zero_progress_streak += 1
                if zero_progress_streak >= 3:
                    break
            else:
                zero_progress_streak = 0

        if len(accumulated) < target_size:
            reason = (
                "provider/budget failure" if last_failed else "insufficient valid unique records"
            )
            warnings.append(
                f"Target size shortfall: accepted {len(accumulated)} of requested {target_size} "
                f"records after {batches_executed} batch(es) ({reason})."
            )

        if storage is not None and slug:
            storage.save_file(
                slug,
                f"{prefix}03_generation/batches/accumulated-rev-{rev}.json",
                json.dumps(accumulated, indent=2),
                overwrite=True,
            )

        return {
            "status": "running",
            "current_stage": AgentName.SYNTHESIZER.value,
            "candidate_records": accumulated,
            "warnings": warnings,
            "errors": errors,
            "transitions": _record_transition(
                state, AgentName.SYNTHESIZER.value, AgentName.CURATOR.value, "batch_generated"
            ),
        }

    async def curator_node(state: WorkflowGraphState) -> dict[str, Any]:
        if _is_cancelled(state, check_cancel):
            return {"status": "cancelled", "current_stage": AgentName.CURATOR.value}

        settings = get_settings()
        dedup_cfg = DeduplicationConfig(
            enabled=settings.deduplication_enabled,
            near_duplicate_enabled=settings.near_duplicate_enabled,
            near_duplicate_threshold=settings.near_duplicate_threshold,
        )
        res = await _run_with_retry(
            curator,
            CuratorInput(
                dataset_type=state["dataset_type"],
                records=list(state.get("candidate_records") or []),
                project_slug=state.get("project_slug"),
                project_id=state.get("project_id", "standalone"),
                workflow_id=state.get("workflow_run_id", "standalone"),
                dataset_name=state.get("dataset_name", "dataset"),
                quarantine_duplicates=True,
                deduplication_config=dedup_cfg,
            ),
            4,
            0,
        )
        warnings = list(state.get("warnings") or []) + res.warnings
        errors = list(state.get("errors") or []) + res.errors

        if res.status == AgentExecutionStatus.FAILED or res.output is None:
            return {
                "status": "failed",
                "current_stage": AgentName.CURATOR.value,
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state, AgentName.CURATOR.value, "failed", "curator_failed"
                ),
            }

        return {
            "status": "running",
            "current_stage": AgentName.CURATOR.value,
            "curated_records": res.output.curated_records,
            "deduplication_result": {
                "metrics": res.output.deduplication_summary,
                "artifact_paths": res.output.artifact_paths,
                "duplicate_record_ids": res.output.duplicate_record_ids,
            },
            "warnings": warnings,
            "errors": errors,
            "transitions": _record_transition(
                state, AgentName.CURATOR.value, AgentName.VALIDATOR.value, "curation_complete"
            ),
        }

    async def validator_node(state: WorkflowGraphState) -> dict[str, Any]:
        if _is_cancelled(state, check_cancel):
            return {"status": "cancelled", "current_stage": AgentName.VALIDATOR.value}

        res = await _run_with_retry(
            validator,
            ValidatorInput(
                schema_id=state.get("schema_id") or state["dataset_type"],
                schema_version=state.get("schema_version", "v1"),
                records=list(state.get("curated_records") or []),
                workflow_id=state.get("workflow_run_id", "standalone"),
                project_id=state.get("project_id", "standalone"),
                project_slug=state.get("project_slug"),
                dataset_name=state.get("dataset_name", "dataset"),
                taxonomy=state.get("spec_taxonomy") or None,
            ),
            5,
            0,
        )
        warnings = list(state.get("warnings") or []) + res.warnings
        errors = list(state.get("errors") or []) + res.errors

        if res.status == AgentExecutionStatus.FAILED or res.output is None:
            return {
                "status": "failed",
                "current_stage": AgentName.VALIDATOR.value,
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state, AgentName.VALIDATOR.value, "failed", "validator_failed"
                ),
            }

        val_dict = res.output.model_dump()
        if not res.output.passed:
            rev = state.get("revision_count", 0)
            max_rev = state.get("max_revisions", 2)
            if rev < max_rev:
                return {
                    "status": "running",
                    "current_stage": AgentName.VALIDATOR.value,
                    "validation_result": val_dict,
                    "revision_count": rev + 1,
                    "warnings": warnings,
                    "errors": errors,
                    "transitions": _record_transition(
                        state,
                        AgentName.VALIDATOR.value,
                        AgentName.SYNTHESIZER.value,
                        "validation_revision_requested",
                    ),
                }
            return {
                "status": "waiting_for_input",
                "current_stage": AgentName.VALIDATOR.value,
                "validation_result": val_dict,
                "clarification_request": {
                    "stage": AgentName.VALIDATOR.value,
                    "reason": "Validation failed after max revisions; human intervention required.",
                },
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state,
                    AgentName.VALIDATOR.value,
                    "waiting_for_input",
                    "validation_blocked_max_revisions",
                ),
            }

        return {
            "status": "running",
            "current_stage": AgentName.VALIDATOR.value,
            "validation_result": val_dict,
            "warnings": warnings,
            "errors": errors,
            "transitions": _record_transition(
                state,
                AgentName.VALIDATOR.value,
                "intelligence_analysis",
                "validation_passed",
            ),
        }

    async def intelligence_analysis_node(state: WorkflowGraphState) -> dict[str, Any]:
        if _is_cancelled(state, check_cancel):
            return {"status": "cancelled", "current_stage": "intelligence_analysis"}

        spec = _spec_from_state(state)
        schema_def = _resolve_active_schema(spec, context.schema_registry)
        warnings = list(state.get("warnings") or [])
        errors = list(state.get("errors") or [])
        records = list(state.get("curated_records") or [])
        history = list(state.get("intelligence_reports_history") or [])
        report_version = len(history) + 1

        intel_service = DatasetIntelligenceService(
            settings=get_settings(),
            storage=context.storage_service,
        )
        try:
            report = intel_service.analyze_in_memory(
                spec=spec,
                records=records,
                project_slug=state.get("project_slug"),
                workflow_run_id=state.get("workflow_run_id"),
                schema=schema_def,
                report_version=report_version,
                near_duplicate_enabled=True,
                near_duplicate_threshold=0.80,
                semantic_similarity_enabled=False,
                include_spec_diagnostics=False,
                persist=context.storage_service is not None,
            )
        except UnsupportedModalityError:
            return {
                "status": "running",
                "current_stage": "intelligence_analysis",
                "intelligence_status": "skipped_unsupported_modality",
                "remaining_deficiencies": [],
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state,
                    "intelligence_analysis",
                    AgentName.REVIEWER.value,
                    "intelligence_skipped_modality",
                ),
            }

        report_dict = report.model_dump()
        coverage_analysis = report.coverage_analysis
        actionable_targets = _resolve_actionable_target_categories(
            spec, report, context.schema_registry
        )
        remaining_deficiencies = (
            [f"missing:{c}" for c in coverage_analysis.missing_categories]
            + [f"underrepresented:{c}" for c in coverage_analysis.underrepresented_categories]
            + [f.finding_id for f in report.findings if f.severity == "error"]
        )
        history.append(
            {
                "report_id": report.report_id,
                "report_version": report_version,
                "deterministic_fingerprint": report.deterministic_fingerprint,
                "findings_by_severity": report.findings_by_severity,
                "deficient_categories": actionable_targets,
            }
        )

        enable_regen = bool(state.get("enable_targeted_regeneration", False))
        attempts = int(state.get("regeneration_attempts") or 0)
        max_attempts = int(state.get("max_regeneration_attempts") or 2)
        eligible = enable_regen and bool(actionable_targets) and attempts < max_attempts

        if eligible:
            return {
                "status": "running",
                "current_stage": "intelligence_analysis",
                "intelligence_report": report_dict,
                "intelligence_reports_history": history,
                "intelligence_status": "regeneration_pending",
                "remaining_deficiencies": remaining_deficiencies,
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state,
                    "intelligence_analysis",
                    "targeted_regeneration",
                    "targeted_regeneration_triggered",
                ),
            }

        if not remaining_deficiencies:
            intel_status = "passed"
        elif not enable_regen:
            intel_status = "passed_with_warnings"
            warnings.append(
                "Intelligence analysis found deficiencies; targeted regeneration is disabled."
            )
        elif not actionable_targets:
            intel_status = "passed_with_warnings"
            warnings.append(
                "Intelligence findings have no actionable taxonomy category targets; "
                "skipping targeted regeneration."
            )
        else:
            intel_status = "unresolved_after_limit"
            warnings.append(
                "Targeted regeneration attempt limit reached with remaining deficiencies."
            )

        return {
            "status": "running",
            "current_stage": "intelligence_analysis",
            "intelligence_report": report_dict,
            "intelligence_reports_history": history,
            "intelligence_status": intel_status,
            "remaining_deficiencies": remaining_deficiencies,
            "warnings": warnings,
            "errors": errors,
            "transitions": _record_transition(
                state,
                "intelligence_analysis",
                AgentName.REVIEWER.value,
                "intelligence_analysis_complete",
            ),
        }

    async def targeted_regeneration_node(state: WorkflowGraphState) -> dict[str, Any]:
        if _is_cancelled(state, check_cancel):
            return {"status": "cancelled", "current_stage": "targeted_regeneration"}

        warnings = list(state.get("warnings") or [])
        errors = list(state.get("errors") or [])
        if not state.get("enable_targeted_regeneration", False):
            return {
                "status": "running",
                "current_stage": "targeted_regeneration",
                "intelligence_status": "skipped_disabled",
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state,
                    "targeted_regeneration",
                    AgentName.REVIEWER.value,
                    "regeneration_disabled",
                ),
            }

        prev_attempts = int(state.get("regeneration_attempts") or 0)
        max_attempts = int(state.get("max_regeneration_attempts") or 2)
        if prev_attempts >= max_attempts:
            warnings.append(
                "Targeted regeneration attempt limit reached; skipping further attempts."
            )
            return {
                "status": "running",
                "current_stage": "targeted_regeneration",
                "intelligence_status": "unresolved_after_limit",
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state,
                    "targeted_regeneration",
                    AgentName.REVIEWER.value,
                    "regeneration_limit_reached",
                ),
            }

        spec = _spec_from_state(state)
        raw_report = state.get("intelligence_report")
        if not isinstance(raw_report, dict):
            return {
                "status": "running",
                "current_stage": "targeted_regeneration",
                "intelligence_status": "skipped_no_report",
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state,
                    "targeted_regeneration",
                    AgentName.REVIEWER.value,
                    "regeneration_no_report",
                ),
            }
        report_obj = DatasetIntelligenceReport.model_validate(raw_report)
        target_cats = _resolve_actionable_target_categories(
            spec, report_obj, context.schema_registry
        )
        if not target_cats:
            warnings.append(
                "No actionable taxonomy target categories resolved; skipping targeted regeneration."
            )
            return {
                "status": "running",
                "current_stage": "targeted_regeneration",
                "intelligence_status": "passed_with_warnings",
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state,
                    "targeted_regeneration",
                    AgentName.REVIEWER.value,
                    "regeneration_no_actionable_targets",
                ),
            }

        existing_records = list(state.get("curated_records") or [])
        outcomes = list(state.get("regeneration_outcomes") or [])
        attempt_number = prev_attempts + 1
        wf_id = str(state.get("workflow_run_id") or "standalone")
        idempotency_key = f"{wf_id}:regen:attempt:{attempt_number}"
        prefix = workflow_artifact_prefix(state.get("workflow_run_id"))
        reservation_rel_path = (
            f"{prefix}04_intelligence/regeneration_attempts/attempt_{attempt_number}.json"
        )
        slug = state.get("project_slug")
        storage = context.storage_service

        def _fail_closed_response(
            err_msg: str,
            reason: str = "regeneration_reconciled_interrupted",
            existing_outcome: RegenerationOutcome | None = None,
        ) -> dict[str, Any]:
            now_iso_local = datetime.now(timezone.utc).isoformat()
            reconciled_outcome = existing_outcome or RegenerationOutcome(
                regeneration_id=idempotency_key,
                reason="Targeted regeneration failed closed without invoking synthesizer",
                target_categories=target_cats,
                max_attempts=1,
                attempts_executed=1,
                existing_accepted_preserved=len(existing_records),
                newly_accepted_count=0,
                total_rejected_count=0,
                resulting_record_count=len(existing_records),
                status="failed",
                attempts=[
                    RegenerationAttemptRecord(
                        attempt=1,
                        target_categories=target_cats,
                        generated_count=0,
                        validated_accepted_count=0,
                        rejected_count=0,
                        status="failed",
                        error=err_msg,
                    )
                ],
                executed_at=now_iso_local,
            )
            if not any(
                o.get("regeneration_id") == reconciled_outcome.regeneration_id for o in outcomes
            ):
                outcomes.append(reconciled_outcome.model_dump())
            warnings.append(err_msg)
            return {
                "status": "running",
                "current_stage": "targeted_regeneration",
                "regeneration_attempts": attempt_number,
                "regeneration_outcomes": outcomes,
                "intelligence_status": "regeneration_interrupted",
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state,
                    "targeted_regeneration",
                    AgentName.REVIEWER.value,
                    reason,
                ),
            }

        if storage is None or not isinstance(slug, str) or not slug.strip():
            return _fail_closed_response(
                "Durable reservation storage or project slug is unavailable; "
                "failing closed without invoking synthesizer.",
                reason="regeneration_reservation_unavailable",
            )

        assert storage is not None
        assert isinstance(slug, str)

        def _read_reservation() -> tuple[dict[str, Any] | None, str | None]:
            try:
                raw_bytes = storage.read_file(slug, reservation_rel_path)
            except FileNotFoundStorageError:
                return None, None
            except Exception as exc:
                return (
                    None,
                    f"Failed to read regeneration reservation ({type(exc).__name__}: {exc}); "
                    "failing closed without overwriting or invoking synthesizer.",
                )

            try:
                data = json.loads(raw_bytes.decode("utf-8"))
            except Exception as exc:
                return (
                    None,
                    f"Corrupted regeneration reservation JSON ({type(exc).__name__}: {exc}); "
                    "failing closed without overwriting or invoking synthesizer.",
                )

            if not isinstance(data, dict):
                return (
                    None,
                    "Invalid regeneration reservation structure (expected JSON object); "
                    "failing closed without overwriting or invoking synthesizer.",
                )

            res_key = data.get("idempotency_key")
            if not isinstance(res_key, str) or res_key != idempotency_key:
                return (
                    None,
                    "Regeneration reservation idempotency key missing or mismatched; "
                    "failing closed without overwriting or invoking synthesizer.",
                )

            res_status = data.get("status")
            if res_status not in ("pending", "running", "completed", "failed"):
                return (
                    None,
                    f"Invalid regeneration reservation status {res_status!r}; "
                    "failing closed without overwriting or invoking synthesizer.",
                )

            raw_outcome = data.get("outcome")
            if res_status == "completed":
                if not isinstance(raw_outcome, dict):
                    return (
                        None,
                        "Completed regeneration reservation is missing outcome payload; "
                        "failing closed without overwriting or invoking synthesizer.",
                    )
                try:
                    RegenerationOutcome.model_validate(raw_outcome)
                except Exception as exc:
                    return (
                        None,
                        f"Completed regeneration reservation has invalid outcome ({exc}); "
                        "failing closed without overwriting or invoking synthesizer.",
                    )
            elif raw_outcome is not None:
                if not isinstance(raw_outcome, dict):
                    return (
                        None,
                        "Regeneration reservation has invalid outcome structure; "
                        "failing closed without overwriting or invoking synthesizer.",
                    )
                try:
                    RegenerationOutcome.model_validate(raw_outcome)
                except Exception as exc:
                    return (
                        None,
                        f"Regeneration reservation has invalid outcome ({exc}); "
                        "failing closed without overwriting or invoking synthesizer.",
                    )

            return data, None

        def _write_reservation(payload: dict[str, Any], *, overwrite: bool = True) -> None:
            storage.save_file(
                slug,
                reservation_rel_path,
                json.dumps(payload, indent=2),
                overwrite=overwrite,
            )

        existing_res, read_error = _read_reservation()
        if read_error is not None:
            return _fail_closed_response(read_error)

        if existing_res is not None:
            res_status = existing_res.get("status")
            if res_status == "completed" and isinstance(existing_res.get("outcome"), dict):
                saved_outcome = RegenerationOutcome.model_validate(existing_res["outcome"])
                if not any(
                    o.get("regeneration_id") == saved_outcome.regeneration_id for o in outcomes
                ):
                    outcomes.append(saved_outcome.model_dump())
                rec_path = existing_res.get("resulting_records_path")
                if saved_outcome.newly_accepted_count > 0 and isinstance(rec_path, str):
                    try:
                        raw_jsonl = storage.read_file(slug, rec_path).decode("utf-8")
                    except Exception:
                        raw_jsonl = ""
                    if raw_jsonl:
                        restored_records = [
                            json.loads(line) for line in raw_jsonl.splitlines() if line.strip()
                        ]
                        return {
                            "status": "running",
                            "current_stage": "targeted_regeneration",
                            "candidate_records": restored_records,
                            "curated_records": restored_records,
                            "regeneration_attempts": attempt_number,
                            "regeneration_outcomes": outcomes,
                            "intelligence_status": "regenerated",
                            "warnings": warnings,
                            "errors": errors,
                            "transitions": _record_transition(
                                state,
                                "targeted_regeneration",
                                AgentName.CURATOR.value,
                                "regeneration_reconciled_completed",
                            ),
                        }
                return {
                    "status": "running",
                    "current_stage": "targeted_regeneration",
                    "regeneration_attempts": attempt_number,
                    "regeneration_outcomes": outcomes,
                    "intelligence_status": "regeneration_failed",
                    "warnings": warnings,
                    "errors": errors,
                    "transitions": _record_transition(
                        state,
                        "targeted_regeneration",
                        AgentName.REVIEWER.value,
                        "regeneration_reconciled_no_new_records",
                    ),
                }

            # Interrupted ('pending' or 'running') or prior 'failed' reservation:
            # Fail closed without re-invoking the synthesizer.
            now_iso = datetime.now(timezone.utc).isoformat()
            err_msg = (
                "Interrupted regeneration attempt detected during recovery; failing closed "
                "without re-invoking synthesizer because provider idempotency is not guaranteed."
            )
            existing_outcome_obj = (
                RegenerationOutcome.model_validate(existing_res["outcome"])
                if isinstance(existing_res.get("outcome"), dict)
                else None
            )
            resp = _fail_closed_response(
                err_msg,
                reason="regeneration_reconciled_interrupted",
                existing_outcome=existing_outcome_obj,
            )
            if res_status in ("pending", "running"):
                try:
                    _write_reservation(
                        {
                            **existing_res,
                            "status": "failed",
                            "updated_at": now_iso,
                            "error": err_msg,
                            "outcome": resp["regeneration_outcomes"][-1],
                        },
                        overwrite=True,
                    )
                except Exception as exc:
                    warnings.append(
                        "Failed to update interrupted reservation status "
                        f"({type(exc).__name__}: {exc})."
                    )
            return resp

        # Persist durable reservation BEFORE invoking synthesis (exclusive create-if-absent)
        now_iso = datetime.now(timezone.utc).isoformat()
        reservation_payload: dict[str, Any] = {
            "idempotency_key": idempotency_key,
            "workflow_run_id": wf_id,
            "attempt_number": attempt_number,
            "status": "pending",
            "target_categories": target_cats,
            "existing_accepted_preserved": len(existing_records),
            "created_at": now_iso,
            "updated_at": now_iso,
            "outcome": None,
            "resulting_records_path": None,
        }
        try:
            _write_reservation(reservation_payload, overwrite=False)
        except FileAlreadyExistsError:
            return _fail_closed_response(
                "Concurrent regeneration reservation already exists; failing closed without "
                "overwriting or invoking synthesizer."
            )
        except Exception as exc:
            return _fail_closed_response(
                "Failed to persist initial regeneration reservation "
                f"({type(exc).__name__}: {exc}); failing closed without invoking synthesizer."
            )

        reservation_payload["status"] = "running"
        reservation_payload["updated_at"] = datetime.now(timezone.utc).isoformat()
        try:
            _write_reservation(reservation_payload, overwrite=True)
        except Exception as exc:
            return _fail_closed_response(
                f"Failed to mark regeneration reservation running ({type(exc).__name__}: {exc}); "
                "failing closed without invoking synthesizer."
            )

        final_records, outcome = await TargetedRegenerator().regenerate(
            spec=spec,
            existing_records=existing_records,
            request=TargetedRegenerationRequest(
                specification_id=str(spec.id),
                workflow_run_id=state.get("workflow_run_id"),
                target_categories=target_cats,
                reason="Workflow-integrated targeted regeneration for intelligence deficiencies",
                records_per_category=2,
                max_attempts=1,
            ),
            context=context,
        )
        outcomes.append(outcome.model_dump())

        if outcome.newly_accepted_count > 0:
            regen_rel_path: str | None = None
            if storage is not None and slug:
                regen_rel_path = (
                    f"{prefix}03_generation/targeted_regen_attempt_{attempt_number}.jsonl"
                )
                jsonl_bytes = (
                    "\n".join(json.dumps(r, ensure_ascii=False) for r in final_records) + "\n"
                ).encode("utf-8")
                storage.save_file(slug, regen_rel_path, jsonl_bytes, overwrite=True)

            _write_reservation(
                {
                    **reservation_payload,
                    "status": "completed",
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "outcome": outcome.model_dump(),
                    "resulting_records_path": regen_rel_path,
                }
            )
            return {
                "status": "running",
                "current_stage": "targeted_regeneration",
                "candidate_records": final_records,
                "curated_records": final_records,
                "regeneration_attempts": attempt_number,
                "regeneration_outcomes": outcomes,
                "intelligence_status": "regenerated",
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state,
                    "targeted_regeneration",
                    AgentName.CURATOR.value,
                    "regeneration_revalidation_required",
                ),
            }

        _write_reservation(
            {
                **reservation_payload,
                "status": "failed",
                "updated_at": datetime.now(timezone.utc).isoformat(),
                "outcome": outcome.model_dump(),
                "resulting_records_path": None,
            }
        )
        warnings.append(
            "Targeted regeneration produced 0 newly accepted records; "
            "preserving existing accepted records."
        )
        return {
            "status": "running",
            "current_stage": "targeted_regeneration",
            "regeneration_attempts": attempt_number,
            "regeneration_outcomes": outcomes,
            "intelligence_status": "regeneration_failed",
            "warnings": warnings,
            "errors": errors,
            "transitions": _record_transition(
                state,
                "targeted_regeneration",
                AgentName.REVIEWER.value,
                "regeneration_no_new_records",
            ),
        }

    async def reviewer_node(state: WorkflowGraphState) -> dict[str, Any]:
        if _is_cancelled(state, check_cancel):
            return {"status": "cancelled", "current_stage": AgentName.REVIEWER.value}

        val_res = state.get("validation_result") or {}
        res = await _run_with_retry(
            reviewer,
            ReviewerInput(
                dataset_name=state["dataset_name"],
                dataset_type=state["dataset_type"],
                records=list(state.get("curated_records") or []),
                validation_summary={
                    "valid_count": val_res.get("valid_count", 0),
                    "invalid_count": val_res.get("invalid_count", 0),
                },
            ),
            6,
            state.get("max_retries", 1),
        )
        warnings = list(state.get("warnings") or []) + res.warnings
        errors = list(state.get("errors") or []) + res.errors

        if res.status == AgentExecutionStatus.FAILED or res.output is None:
            return {
                "status": "failed",
                "current_stage": AgentName.REVIEWER.value,
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state, AgentName.REVIEWER.value, "failed", "reviewer_failed"
                ),
            }

        rev_dict = res.output.model_dump()
        if res.status == AgentExecutionStatus.NEEDS_REVISION:
            rev = state.get("revision_count", 0)
            max_rev = state.get("max_revisions", 2)
            if rev < max_rev:
                return {
                    "status": "running",
                    "current_stage": AgentName.REVIEWER.value,
                    "review_result": rev_dict,
                    "revision_count": rev + 1,
                    "warnings": warnings,
                    "errors": errors,
                    "transitions": _record_transition(
                        state,
                        AgentName.REVIEWER.value,
                        AgentName.SYNTHESIZER.value,
                        "reviewer_revision_requested",
                    ),
                }
            return {
                "status": "waiting_for_input",
                "current_stage": AgentName.REVIEWER.value,
                "review_result": rev_dict,
                "clarification_request": {
                    "stage": AgentName.REVIEWER.value,
                    "reason": "Reviewer requested revision after max revisions.",
                },
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state,
                    AgentName.REVIEWER.value,
                    "waiting_for_input",
                    "reviewer_max_revisions",
                ),
            }

        if res.status == AgentExecutionStatus.BLOCKED:
            return {
                "status": "waiting_for_input",
                "current_stage": AgentName.REVIEWER.value,
                "review_result": rev_dict,
                "clarification_request": {
                    "stage": AgentName.REVIEWER.value,
                    "reason": "Reviewer blocked dataset; human decision required.",
                },
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state, AgentName.REVIEWER.value, "waiting_for_input", "reviewer_blocked"
                ),
            }

        return {
            "status": "running",
            "current_stage": AgentName.REVIEWER.value,
            "review_result": rev_dict,
            "warnings": warnings,
            "errors": errors,
            "transitions": _record_transition(
                state, AgentName.REVIEWER.value, AgentName.BENCHMARKER.value, "review_passed"
            ),
        }

    async def benchmarker_node(state: WorkflowGraphState) -> dict[str, Any]:
        if _is_cancelled(state, check_cancel):
            return {"status": "cancelled", "current_stage": AgentName.BENCHMARKER.value}

        records = list(state.get("curated_records") or [])
        val_res = state.get("validation_result") or {}
        raw_split_cfg = state.get("split_config")
        split_cfg = SplitConfig.model_validate(raw_split_cfg) if raw_split_cfg else None
        res = await _run_with_retry(
            benchmarker,
            BenchmarkerInput(
                dataset_name=state["dataset_name"],
                dataset_type=state["dataset_type"],
                record_count=len(records),
                records=records,
                schema_id=state.get("schema_id") or state["dataset_type"],
                schema_version=state.get("schema_version", "v1"),
                valid_record_count=val_res.get("valid_count"),
                workflow_id=state.get("workflow_run_id", "standalone"),
                project_id=state.get("project_id", "standalone"),
                project_slug=state.get("project_slug"),
                split_config=split_cfg,
            ),
            7,
            0,
        )
        warnings = list(state.get("warnings") or []) + res.warnings
        errors = list(state.get("errors") or []) + res.errors

        return {
            "status": "running",
            "current_stage": AgentName.BENCHMARKER.value,
            "benchmark_result": res.output.model_dump() if res.output else None,
            "warnings": warnings,
            "errors": errors,
            "transitions": _record_transition(
                state, AgentName.BENCHMARKER.value, AgentName.EXPORTER.value, "benchmark_complete"
            ),
        }

    async def exporter_node(state: WorkflowGraphState) -> dict[str, Any]:
        if _is_cancelled(state, check_cancel):
            return {"status": "cancelled", "current_stage": AgentName.EXPORTER.value}

        records = list(state.get("curated_records") or [])
        val_res = state.get("validation_result") or {}
        dedup_res = state.get("deduplication_result") or {}
        rev_res = state.get("review_result") or {}
        bench_res = state.get("benchmark_result") or {}
        raw_formats = state.get("export_formats")
        formats = [ExportFormat(f) for f in raw_formats] if raw_formats else None

        res = await _run_with_retry(
            exporter,
            ExporterInput(
                project_slug=state["project_slug"],
                dataset_name=state["dataset_name"],
                schema_id=state.get("schema_id") or state["dataset_type"],
                schema_version=state.get("schema_version", "v1"),
                record_count=len(records),
                validation_passed=bool(val_res.get("passed", False)),
                review_status=str(rev_res.get("review_status", "blocked")),
                project_id=state.get("project_id", "standalone"),
                workflow_id=state.get("workflow_run_id", "standalone"),
                dataset_type=state["dataset_type"],
                description=state.get("description", ""),
                records=records,
                formats=formats,
                splits=bench_res.get("splits") or None,
                validation_summary={
                    "status": val_res.get("status"),
                    "total_records": val_res.get("total_records"),
                    "valid_count": val_res.get("valid_count"),
                    "invalid_count": val_res.get("invalid_count"),
                    "warning_count": val_res.get("warning_count"),
                },
                deduplication_summary=dedup_res.get("metrics"),
                benchmark_summary={
                    "record_count": bench_res.get("record_count"),
                    "quality_metrics": bench_res.get("quality_metrics"),
                },
                split_summary=bench_res.get("split_summary"),
                provenance_summary=val_res.get("provenance_summary"),
                configured_sources=list(state.get("configured_sources") or []),
            ),
            8,
            0,
        )
        warnings = list(state.get("warnings") or []) + res.warnings
        errors = list(state.get("errors") or []) + res.errors

        if res.status in (AgentExecutionStatus.BLOCKED, AgentExecutionStatus.FAILED):
            return {
                "status": "failed",
                "current_stage": AgentName.EXPORTER.value,
                "export_result": res.output.model_dump() if res.output else None,
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state, AgentName.EXPORTER.value, "failed", "export_blocked"
                ),
            }

        final_status = "completed_with_warnings" if warnings else "completed"
        return {
            "status": final_status,
            "current_stage": AgentName.EXPORTER.value,
            "export_result": res.output.model_dump() if res.output else None,
            "warnings": warnings,
            "errors": errors,
            "transitions": _record_transition(
                state, AgentName.EXPORTER.value, final_status, "export_handoff_ready"
            ),
        }

    def _route_entry(state: WorkflowGraphState) -> str:
        resume = state.get("resume_from_stage")
        if resume == AgentName.SYNTHESIZER.value:
            return AgentName.SYNTHESIZER.value
        if resume == AgentName.RESEARCHER.value:
            return AgentName.RESEARCHER.value
        return AgentName.PLANNER.value

    def _route_after_planner(state: WorkflowGraphState) -> str:
        if state.get("status") in ("cancelled", "failed", "waiting_for_input"):
            return str(END)
        return "spec_diagnostics"

    def _route_after_spec_diagnostics(state: WorkflowGraphState) -> str:
        if state.get("status") in ("cancelled", "failed"):
            return str(END)
        return AgentName.RESEARCHER.value

    def _route_after_researcher(state: WorkflowGraphState) -> str:
        if state.get("status") in ("cancelled", "failed"):
            return str(END)
        return AgentName.SYNTHESIZER.value

    def _route_after_synthesizer(state: WorkflowGraphState) -> str:
        if state.get("status") in ("cancelled", "failed"):
            return str(END)
        return AgentName.CURATOR.value

    def _route_after_curator(state: WorkflowGraphState) -> str:
        if state.get("status") in ("cancelled", "failed"):
            return str(END)
        return AgentName.VALIDATOR.value

    def _route_after_validator(state: WorkflowGraphState) -> str:
        status = state.get("status")
        if status in ("cancelled", "failed", "waiting_for_input"):
            return str(END)
        val = state.get("validation_result") or {}
        if not val.get("passed", False):
            return AgentName.SYNTHESIZER.value
        return "intelligence_analysis"

    def _route_after_intelligence_analysis(state: WorkflowGraphState) -> str:
        if state.get("status") in ("cancelled", "failed"):
            return str(END)
        if state.get("intelligence_status") == "regeneration_pending":
            return "targeted_regeneration"
        return AgentName.REVIEWER.value

    def _route_after_targeted_regeneration(state: WorkflowGraphState) -> str:
        if state.get("status") in ("cancelled", "failed"):
            return str(END)
        if state.get("intelligence_status") == "regenerated":
            return AgentName.CURATOR.value
        return AgentName.REVIEWER.value

    def _route_after_reviewer(state: WorkflowGraphState) -> str:
        status = state.get("status")
        if status in ("cancelled", "failed", "waiting_for_input"):
            return str(END)
        rev = state.get("review_result") or {}
        if rev.get("review_status") == "needs_revision":
            return AgentName.SYNTHESIZER.value
        return AgentName.BENCHMARKER.value

    graph: StateGraph[WorkflowGraphState, None, WorkflowGraphState, WorkflowGraphState] = (
        StateGraph(WorkflowGraphState)
    )
    graph.add_node(AgentName.PLANNER.value, planner_node)
    graph.add_node("spec_diagnostics", spec_diagnostics_node)
    graph.add_node(AgentName.RESEARCHER.value, researcher_node)
    graph.add_node(AgentName.SYNTHESIZER.value, synthesizer_node)
    graph.add_node(AgentName.CURATOR.value, curator_node)
    graph.add_node(AgentName.VALIDATOR.value, validator_node)
    graph.add_node("intelligence_analysis", intelligence_analysis_node)
    graph.add_node("targeted_regeneration", targeted_regeneration_node)
    graph.add_node(AgentName.REVIEWER.value, reviewer_node)
    graph.add_node(AgentName.BENCHMARKER.value, benchmarker_node)
    graph.add_node(AgentName.EXPORTER.value, exporter_node)

    graph.add_conditional_edges(START, _route_entry)
    graph.add_conditional_edges(AgentName.PLANNER.value, _route_after_planner)
    graph.add_conditional_edges("spec_diagnostics", _route_after_spec_diagnostics)
    graph.add_conditional_edges(AgentName.RESEARCHER.value, _route_after_researcher)
    graph.add_conditional_edges(AgentName.SYNTHESIZER.value, _route_after_synthesizer)
    graph.add_conditional_edges(AgentName.CURATOR.value, _route_after_curator)
    graph.add_conditional_edges(AgentName.VALIDATOR.value, _route_after_validator)
    graph.add_conditional_edges("intelligence_analysis", _route_after_intelligence_analysis)
    graph.add_conditional_edges("targeted_regeneration", _route_after_targeted_regeneration)
    graph.add_conditional_edges(AgentName.REVIEWER.value, _route_after_reviewer)
    graph.add_edge(AgentName.BENCHMARKER.value, AgentName.EXPORTER.value)
    graph.add_edge(AgentName.EXPORTER.value, END)

    return graph.compile(checkpointer=checkpointer)
