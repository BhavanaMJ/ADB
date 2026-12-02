"""LangGraph multi-agent workflow orchestration for ADB."""

from collections.abc import Callable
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
from app.exporting import ExportFormat
from app.storage import workflow_artifact_prefix
from app.validators import DeduplicationConfig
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
            state.get("schema_id")
            or res.output.recommended_schema_id
            or state["dataset_type"]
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
                state, AgentName.PLANNER.value, AgentName.RESEARCHER.value, "plan_ready"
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
        res = await _run_with_retry(
            synthesizer,
            SynthesizerInput(
                dataset_name=state["dataset_name"],
                dataset_type=state["dataset_type"],
                description=state.get("description") or "Dataset synthesis",
                schema_id=state.get("schema_id") or state["dataset_type"],
                schema_version=state.get("schema_version", "v1"),
                batch_size=state.get("batch_size", 5),
                batch_id=f"batch-rev-{rev}",
                revision_feedback=feedback,
                acquired_examples=list(state.get("acquired_sources") or []),
            ),
            3,
            state.get("max_retries", 1),
        )
        warnings = list(state.get("warnings") or []) + res.warnings
        errors = list(state.get("errors") or []) + res.errors

        if res.status == AgentExecutionStatus.FAILED or res.output is None:
            return {
                "status": "failed",
                "current_stage": AgentName.SYNTHESIZER.value,
                "warnings": warnings,
                "errors": errors,
                "transitions": _record_transition(
                    state, AgentName.SYNTHESIZER.value, "failed", "synthesizer_failed"
                ),
            }

        if context.storage_service is not None:
            import json

            prefix = workflow_artifact_prefix(state.get("workflow_run_id"))
            context.storage_service.save_file(
                state["project_slug"],
                f"{prefix}03_generation/batches/{res.output.batch_id}.json",
                json.dumps(res.output.records, indent=2),
                overwrite=True,
            )

        return {
            "status": "running",
            "current_stage": AgentName.SYNTHESIZER.value,
            "candidate_records": res.output.records,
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
                state, AgentName.VALIDATOR.value, AgentName.REVIEWER.value, "validation_passed"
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
    graph.add_node(AgentName.RESEARCHER.value, researcher_node)
    graph.add_node(AgentName.SYNTHESIZER.value, synthesizer_node)
    graph.add_node(AgentName.CURATOR.value, curator_node)
    graph.add_node(AgentName.VALIDATOR.value, validator_node)
    graph.add_node(AgentName.REVIEWER.value, reviewer_node)
    graph.add_node(AgentName.BENCHMARKER.value, benchmarker_node)
    graph.add_node(AgentName.EXPORTER.value, exporter_node)

    graph.add_conditional_edges(START, _route_entry)
    graph.add_conditional_edges(AgentName.PLANNER.value, _route_after_planner)
    graph.add_conditional_edges(AgentName.RESEARCHER.value, _route_after_researcher)
    graph.add_conditional_edges(AgentName.SYNTHESIZER.value, _route_after_synthesizer)
    graph.add_conditional_edges(AgentName.CURATOR.value, _route_after_curator)
    graph.add_conditional_edges(AgentName.VALIDATOR.value, _route_after_validator)
    graph.add_conditional_edges(AgentName.REVIEWER.value, _route_after_reviewer)
    graph.add_edge(AgentName.BENCHMARKER.value, AgentName.EXPORTER.value)
    graph.add_edge(AgentName.EXPORTER.value, END)

    return graph.compile(checkpointer=checkpointer)
