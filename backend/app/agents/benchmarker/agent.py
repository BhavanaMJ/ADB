"""Benchmarker agent: executes deterministic dataset profiling, metrics, and splitting."""

import time
from datetime import datetime, timezone
from typing import Any

from pydantic import BaseModel, Field

from app.agents.base import (
    AgentExecutionContext,
    AgentExecutionStatus,
    AgentName,
    AgentResult,
    BaseAgent,
)
from app.benchmarking import BenchmarkEngine, SplitConfig


class BenchmarkerInput(BaseModel):
    """Input contract for the Benchmarker agent."""

    dataset_name: str = Field(min_length=1)
    dataset_type: str = Field(min_length=1)
    record_count: int = Field(ge=0)
    requested_methods: list[str] = Field(default_factory=list)
    records: list[dict[str, Any]] | None = None
    schema_id: str | None = None
    schema_version: str = "v1"
    valid_record_count: int | None = None
    workflow_id: str = "standalone"
    project_id: str = "standalone"
    project_slug: str | None = None
    split_config: SplitConfig | None = None


class BenchmarkerOutput(BaseModel):
    """Deterministic benchmark profile, quality metrics, splits, and report references."""

    readiness: str
    record_count: int = Field(ge=0)
    missing_prerequisites: list[str] = Field(default_factory=list)
    unsupported_methods: list[str] = Field(default_factory=list)
    handoff_note: str
    profile: dict[str, Any] = Field(default_factory=dict)
    quality_metrics: list[dict[str, Any]] = Field(default_factory=list)
    dataset_type_metrics: dict[str, Any] = Field(default_factory=dict)
    unsupported_metrics: list[dict[str, Any]] = Field(default_factory=list)
    split_summary: dict[str, Any] = Field(default_factory=dict)
    leakage_findings: list[dict[str, Any]] = Field(default_factory=list)
    splits: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)
    report_paths: dict[str, str] = Field(default_factory=dict)


class BenchmarkerAgent(BaseAgent[BenchmarkerOutput]):
    """Agent 7: Executes deterministic profiling, metrics, splits, and leakage checks."""

    agent_name = AgentName.BENCHMARKER
    description = (
        "Profiles candidate datasets, computes transparent quality metrics, "
        "optional splits, and leakage checks."
    )
    uses_llm = False
    prompt_version = "v1"
    capabilities = [
        "dataset_profiling",
        "quality_metrics",
        "dataset_splitting",
        "leakage_detection",
    ]

    async def execute(
        self,
        agent_input: BaseModel,
        context: AgentExecutionContext,
    ) -> AgentResult[BenchmarkerOutput]:
        started_at = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        data = BenchmarkerInput.model_validate(agent_input.model_dump())

        if data.requested_methods:
            return AgentResult[BenchmarkerOutput](
                agent_name=self.agent_name,
                status=AgentExecutionStatus.UNSUPPORTED,
                input_summary={
                    "dataset_name": data.dataset_name,
                    "record_count": data.record_count,
                },
                output=BenchmarkerOutput(
                    readiness="unsupported_methods_requested",
                    record_count=data.record_count,
                    unsupported_methods=list(data.requested_methods),
                    handoff_note=(
                        "Requested external model evaluation methods are unsupported "
                        "without prediction/reference fields."
                    ),
                ),
                warnings=["Requested external benchmark methods are unsupported."],
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                prompt_version=self.prompt_version,
            )

        if data.records is None:
            missing = (
                ["Dataset has zero records available for benchmarking."]
                if data.record_count == 0
                else []
            )
            return AgentResult[BenchmarkerOutput](
                agent_name=self.agent_name,
                status=(
                    AgentExecutionStatus.PASSED_WITH_WARNINGS
                    if missing
                    else AgentExecutionStatus.SUCCESS
                ),
                input_summary={
                    "dataset_name": data.dataset_name,
                    "record_count": data.record_count,
                },
                output=BenchmarkerOutput(
                    readiness="handoff_ready" if not missing else "not_ready",
                    record_count=data.record_count,
                    missing_prerequisites=missing,
                    handoff_note="Benchmark handoff prepared.",
                ),
                warnings=missing,
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                prompt_version=self.prompt_version,
            )

        schema_id = data.schema_id or data.dataset_type
        schema_def = None
        if context.schema_registry is not None:
            try:
                schema_def = context.schema_registry.load_schema(
                    schema_id, version=data.schema_version
                )
            except Exception:
                schema_def = None

        engine = BenchmarkEngine()
        report, split_result = engine.run(
            records=data.records,
            dataset_name=data.dataset_name,
            dataset_type=data.dataset_type,
            schema_id=schema_id,
            schema_version=data.schema_version,
            schema=schema_def,
            valid_record_count=data.valid_record_count,
            workflow_id=data.workflow_id,
            project_id=data.project_id,
            split_config=data.split_config,
        )

        report_paths: dict[str, str] = {}
        if context.storage_service is not None and data.project_slug:
            report_paths = engine.persist_report(
                context.storage_service,
                data.project_slug,
                report,
            )

        missing_prereqs: list[str] = []
        if not data.records:
            missing_prereqs.append("Dataset has zero records available for benchmarking.")

        warnings = list(missing_prereqs)
        if report.leakage_findings:
            warnings.append(
                f"Detected {len(report.leakage_findings)} cross-split leakage finding(s)."
            )

        return AgentResult[BenchmarkerOutput](
            agent_name=self.agent_name,
            status=(
                AgentExecutionStatus.PASSED_WITH_WARNINGS
                if warnings
                else AgentExecutionStatus.SUCCESS
            ),
            input_summary={
                "dataset_name": data.dataset_name,
                "record_count": len(data.records),
            },
            output=BenchmarkerOutput(
                readiness="completed" if data.records else "not_ready",
                record_count=len(data.records),
                missing_prerequisites=missing_prereqs,
                handoff_note="Deterministic dataset profiling and benchmarking complete.",
                profile=report.profile.model_dump(mode="json"),
                quality_metrics=[m.model_dump(mode="json") for m in report.quality_metrics],
                dataset_type_metrics=report.dataset_type_metrics,
                unsupported_metrics=[
                    m.model_dump(mode="json") for m in report.unsupported_metrics
                ],
                split_summary=report.split_summary,
                leakage_findings=[f.model_dump(mode="json") for f in report.leakage_findings],
                splits=split_result.splits if split_result.enabled else {},
                report_paths=report_paths,
            ),
            warnings=warnings,
            started_at=started_at,
            completed_at=datetime.now(timezone.utc),
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            prompt_version=self.prompt_version,
        )
