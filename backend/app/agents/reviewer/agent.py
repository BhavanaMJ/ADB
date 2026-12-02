"""Reviewer agent: independently assesses dataset quality, bias, and provenance."""

import json
import time
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.agents.base import (
    AgentExecutionContext,
    AgentExecutionStatus,
    AgentName,
    AgentResult,
    BaseAgent,
)
from app.llm import LLMError, LLMRequest, TaskType


class ReviewerInput(BaseModel):
    """Input contract for the Reviewer agent."""

    dataset_name: str = Field(min_length=1)
    dataset_type: str = Field(min_length=1)
    records: list[dict[str, Any]] = Field(default_factory=list)
    validation_summary: dict[str, Any] = Field(default_factory=dict)
    sample_limit: int = Field(default=10, ge=1, le=50)


class ReviewFinding(BaseModel):
    """Actionable quality or provenance finding from the Reviewer agent."""

    severity: Literal["info", "warning", "blocking"]
    category: str
    message: str
    record_ids: list[str] = Field(default_factory=list)


class ReviewerOutput(BaseModel):
    """Structured review assessment output."""

    review_status: Literal["passed", "passed_with_warnings", "needs_revision", "blocked"]
    findings: list[ReviewFinding] = Field(default_factory=list)
    licensing_concerns: list[str] = Field(default_factory=list)
    coverage_gaps: list[str] = Field(default_factory=list)
    human_review_performed: bool = False


class ReviewerAgent(BaseAgent[ReviewerOutput]):
    """Agent 6: Independently evaluates candidate dataset quality and flags concerns."""

    agent_name = AgentName.REVIEWER
    description = "Assesses candidate dataset quality, alignment, bias, and provenance concerns."
    uses_llm = True
    prompt_version = "v1"
    capabilities = ["quality_review", "bias_assessment", "provenance_review"]

    async def execute(
        self,
        agent_input: BaseModel,
        context: AgentExecutionContext,
    ) -> AgentResult[ReviewerOutput]:
        started_at = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        data = ReviewerInput.model_validate(agent_input.model_dump())

        if context.model_router is None or context.prompt_registry is None:
            return AgentResult[ReviewerOutput](
                agent_name=self.agent_name,
                status=AgentExecutionStatus.FAILED,
                input_summary={"dataset_name": data.dataset_name},
                errors=["ModelRouter and PromptRegistry are required for ReviewerAgent"],
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                prompt_version=self.prompt_version,
            )

        sample = data.records[: data.sample_limit]
        rendered = context.prompt_registry.render(
            self.agent_name.value,
            version=self.prompt_version or "v1",
            variables={
                "dataset_name": data.dataset_name,
                "dataset_type": data.dataset_type,
                "validation_summary": json.dumps(data.validation_summary),
                "sample_records": json.dumps(sample, ensure_ascii=False),
            },
        )

        try:
            llm_res = await context.model_router.route(
                LLMRequest(
                    system_message=rendered.system_prompt,
                    user_message=rendered.user_prompt,
                    task_type=TaskType.CONTENT_REVIEW,
                    metadata={"agent": self.agent_name.value},
                ),
                structured=True,
            )
        except LLMError as exc:
            return AgentResult[ReviewerOutput](
                agent_name=self.agent_name,
                status=AgentExecutionStatus.FAILED,
                input_summary={"dataset_name": data.dataset_name},
                errors=[str(exc)],
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                prompt_version=rendered.version,
                retryable=True,
            )

        parsed = llm_res.parsed_json or {}
        review_status_raw = parsed.get("review_status")
        if review_status_raw not in (
            "passed",
            "passed_with_warnings",
            "needs_revision",
            "blocked",
        ):
            return AgentResult[ReviewerOutput](
                agent_name=self.agent_name,
                status=AgentExecutionStatus.FAILED,
                input_summary={"dataset_name": data.dataset_name},
                errors=[f"Invalid review_status returned by model: {review_status_raw!r}"],
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                model_provider=llm_res.provider.value,
                model_name=llm_res.model,
                prompt_version=rendered.version,
                usage_metadata=llm_res.usage.model_dump(),
            )

        output = ReviewerOutput.model_validate(
            {
                "review_status": review_status_raw,
                "findings": parsed.get("findings", []),
                "licensing_concerns": parsed.get("licensing_concerns", []),
                "coverage_gaps": parsed.get("coverage_gaps", []),
                # Never claim human review occurred automatically.
                "human_review_performed": False,
            }
        )

        status_map = {
            "passed": AgentExecutionStatus.SUCCESS,
            "passed_with_warnings": AgentExecutionStatus.PASSED_WITH_WARNINGS,
            "needs_revision": AgentExecutionStatus.NEEDS_REVISION,
            "blocked": AgentExecutionStatus.BLOCKED,
        }
        warnings = [
            f.message for f in output.findings if f.severity == "warning"
        ] + output.licensing_concerns
        errors = [f.message for f in output.findings if f.severity == "blocking"]

        return AgentResult[ReviewerOutput](
            agent_name=self.agent_name,
            status=status_map[output.review_status],
            input_summary={"dataset_name": data.dataset_name, "sampled_count": len(sample)},
            output=output,
            warnings=warnings,
            errors=errors,
            started_at=started_at,
            completed_at=datetime.now(timezone.utc),
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            model_provider=llm_res.provider.value,
            model_name=llm_res.model,
            prompt_version=rendered.version,
            usage_metadata=llm_res.usage.model_dump(),
        )
