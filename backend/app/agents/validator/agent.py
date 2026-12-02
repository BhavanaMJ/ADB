"""Validator agent: performs deterministic structural and schema checks."""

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


class ValidatorInput(BaseModel):
    """Input contract for the Validator agent."""

    schema_id: str = Field(min_length=1)
    schema_version: str = "v1"
    records: list[dict[str, Any]] = Field(default_factory=list)


class RecordValidationFinding(BaseModel):
    """Record-level validation result."""

    record_id: str
    valid: bool
    issues: list[RecordValidationIssue] = Field(default_factory=list)


class ValidatorOutput(BaseModel):
    """Summary counts and record-level findings from structural validation."""

    schema_id: str
    schema_version: str
    total_records: int = Field(ge=0)
    valid_count: int = Field(ge=0)
    invalid_count: int = Field(ge=0)
    warning_count: int = Field(ge=0)
    passed: bool
    findings: list[RecordValidationFinding] = Field(default_factory=list)


class ValidatorAgent(BaseAgent[ValidatorOutput]):
    """Agent 5: Performs deterministic structural and schema checks in Python."""

    agent_name = AgentName.VALIDATOR
    description = "Validates candidate records against registered schemas and basic constraints."
    uses_llm = False
    prompt_version = "v1"
    capabilities = ["schema_validation", "constraint_checks", "record_findings"]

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

        schema_def = context.schema_registry.load_schema(
            data.schema_id,
            version=data.schema_version,
        )

        if not data.records:
            return AgentResult[ValidatorOutput](
                agent_name=self.agent_name,
                status=AgentExecutionStatus.BLOCKED,
                input_summary={"schema_id": data.schema_id, "total_records": 0},
                output=ValidatorOutput(
                    schema_id=data.schema_id,
                    schema_version=data.schema_version,
                    total_records=0,
                    valid_count=0,
                    invalid_count=0,
                    warning_count=0,
                    passed=False,
                ),
                errors=["Cannot pass structural validation with zero records"],
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                prompt_version=self.prompt_version,
            )

        findings: list[RecordValidationFinding] = []
        valid_count = 0
        invalid_count = 0
        warning_count = 0

        for idx, record in enumerate(data.records, start=1):
            record_id = str(record.get("record_id") or f"record-{idx}")
            issues = context.schema_registry.validate_record(schema_def, record)
            errors_for_record = [i for i in issues if i.severity == "error"]
            warnings_for_record = [i for i in issues if i.severity == "warning"]
            warning_count += len(warnings_for_record)

            is_valid = len(errors_for_record) == 0
            if is_valid:
                valid_count += 1
            else:
                invalid_count += 1

            findings.append(
                RecordValidationFinding(
                    record_id=record_id,
                    valid=is_valid,
                    issues=issues,
                )
            )

        passed = invalid_count == 0
        errors: list[str] = []
        warnings: list[str] = []
        if not passed:
            errors.append(
                f"{invalid_count} of {len(data.records)} records failed schema validation"
            )
        if warning_count > 0:
            warnings.append(f"{warning_count} structural warning(s) detected")

        status = (
            AgentExecutionStatus.BLOCKED
            if not passed
            else (
                AgentExecutionStatus.PASSED_WITH_WARNINGS
                if warnings
                else AgentExecutionStatus.SUCCESS
            )
        )
        return AgentResult[ValidatorOutput](
            agent_name=self.agent_name,
            status=status,
            input_summary={
                "schema_id": data.schema_id,
                "schema_version": data.schema_version,
                "total_records": len(data.records),
            },
            output=ValidatorOutput(
                schema_id=data.schema_id,
                schema_version=data.schema_version,
                total_records=len(data.records),
                valid_count=valid_count,
                invalid_count=invalid_count,
                warning_count=warning_count,
                passed=passed,
                findings=findings,
            ),
            warnings=warnings,
            errors=errors,
            started_at=started_at,
            completed_at=datetime.now(timezone.utc),
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            prompt_version=self.prompt_version,
        )
