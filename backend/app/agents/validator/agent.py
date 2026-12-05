"""Validator agent: executes the deterministic schema & quality validation pipeline."""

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
from app.registries import RecordValidationIssue
from app.validators import ExtraFieldPolicy, FindingSeverity, ValidationPipeline, ValidationStatus


class ValidatorInput(BaseModel):
    """Input contract for the Validator agent."""

    schema_id: str = Field(min_length=1)
    schema_version: str = "v1"
    records: list[dict[str, Any]] = Field(default_factory=list)
    workflow_id: str = "standalone"
    project_id: str = "standalone"
    project_slug: str | None = None
    dataset_name: str = "dataset"
    extra_field_policy: ExtraFieldPolicy = ExtraFieldPolicy.PRESERVE_INFO
    taxonomy: dict[str, Any] | None = None


class RecordValidationFinding(BaseModel):
    """Record-level validation result."""

    record_id: str
    valid: bool
    issues: list[RecordValidationIssue] = Field(default_factory=list)


class ValidatorOutput(BaseModel):
    """Summary counts, status, report references, and record-level findings."""

    schema_id: str
    schema_version: str
    total_records: int = Field(ge=0)
    valid_count: int = Field(ge=0)
    invalid_count: int = Field(ge=0)
    warning_count: int = Field(ge=0)
    error_count: int = Field(ge=0)
    info_count: int = Field(ge=0)
    passed: bool
    status: str = ValidationStatus.FAILED.value
    duplicate_record_ids: list[str] = Field(default_factory=list)
    provenance_summary: dict[str, Any] = Field(default_factory=dict)
    report_paths: dict[str, str] = Field(default_factory=dict)
    findings: list[RecordValidationFinding] = Field(default_factory=list)


class ValidatorAgent(BaseAgent[ValidatorOutput]):
    """Agent 5: Executes deterministic structural, quality, and provenance validation."""

    agent_name = AgentName.VALIDATOR
    description = "Validates candidate records against registered schemas and quality rules."
    uses_llm = False
    prompt_version = "v1"
    capabilities = [
        "schema_validation",
        "quality_validation",
        "constraint_checks",
        "record_findings",
    ]

    async def execute(
        self,
        agent_input: BaseModel,
        context: AgentExecutionContext,
    ) -> AgentResult[ValidatorOutput]:
        started_at = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        data = ValidatorInput.model_validate(agent_input.model_dump())

        if context.schema_registry is None:
            return AgentResult[ValidatorOutput](
                agent_name=self.agent_name,
                status=AgentExecutionStatus.FAILED,
                input_summary={"schema_id": data.schema_id},
                errors=["SchemaRegistry is required for ValidatorAgent"],
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                prompt_version=self.prompt_version,
            )

        pipeline = ValidationPipeline()
        report = pipeline.validate(
            schema_registry=context.schema_registry,
            schema_id=data.schema_id,
            schema_version=data.schema_version,
            records=data.records,
            workflow_id=data.workflow_id,
            project_id=data.project_id,
            dataset_name=data.dataset_name,
            extra_field_policy=data.extra_field_policy,
            taxonomy=data.taxonomy,
        )

        report_paths: dict[str, str] = {}
        if context.storage_service is not None and data.project_slug:
            report_paths = pipeline.persist_report(
                context.storage_service,
                data.project_slug,
                report,
            )

        # Map pipeline findings back to per-record RecordValidationFinding list
        by_record: dict[str, list[RecordValidationIssue]] = {}
        for idx, rec in enumerate(data.records, start=1):
            rid = str(rec.get("record_id") or f"row-{idx}")
            by_record.setdefault(rid, [])
        for f in report.findings:
            if f.record_id is None or f.severity == FindingSeverity.INFO:
                continue
            by_record.setdefault(f.record_id, []).append(
                RecordValidationIssue(
                    field=f.field,
                    severity="error" if f.severity == FindingSeverity.ERROR else "warning",
                    message=f.message,
                )
            )
        record_findings = [
            RecordValidationFinding(
                record_id=rid,
                valid=not any(issue.severity == "error" for issue in issues),
                issues=issues,
            )
            for rid, issues in by_record.items()
        ]

        errors: list[str] = []
        warnings: list[str] = []
        if not report.passed:
            if report.total_records == 0:
                errors.append("Cannot pass structural validation with zero records")
            else:
                errors.append(
                    f"{report.invalid_records} of {report.total_records} records failed validation"
                )
        if report.warning_count > 0:
            warnings.append(f"{report.warning_count} quality/structural warning(s) detected")

        if not report.passed:
            exec_status = AgentExecutionStatus.BLOCKED
        elif warnings:
            exec_status = AgentExecutionStatus.PASSED_WITH_WARNINGS
        else:
            exec_status = AgentExecutionStatus.SUCCESS

        return AgentResult[ValidatorOutput](
            agent_name=self.agent_name,
            status=exec_status,
            input_summary={
                "schema_id": data.schema_id,
                "schema_version": data.schema_version,
                "total_records": report.total_records,
            },
            output=ValidatorOutput(
                schema_id=report.schema_id,
                schema_version=report.schema_version,
                total_records=report.total_records,
                valid_count=report.valid_records,
                invalid_count=report.invalid_records,
                warning_count=report.warning_count,
                error_count=report.error_count,
                info_count=report.info_count,
                passed=report.passed,
                status=report.status.value,
                duplicate_record_ids=report.duplicate_record_ids,
                provenance_summary=report.provenance_summary,
                report_paths=report_paths,
                findings=record_findings,
            ),
            warnings=warnings,
            errors=errors,
            started_at=started_at,
            completed_at=datetime.now(timezone.utc),
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            prompt_version=self.prompt_version,
        )
