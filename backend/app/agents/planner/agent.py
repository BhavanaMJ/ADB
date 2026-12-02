"""Planner agent: converts dataset specifications into structured execution plans."""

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
from app.llm import LLMError, LLMRequest, TaskType


class PlannerInput(BaseModel):
    """Input contract for the Planner agent."""

    project_name: str = Field(min_length=1)
    dataset_name: str = Field(min_length=1)
    dataset_type: str = Field(min_length=1)
    description: str = ""
    target_size: int | None = Field(default=None, ge=1)
    schema_id: str | None = None
    schema_version: str = "v1"
    template_id: str | None = None
    human_clarification: dict[str, Any] | None = None


class PlanStage(BaseModel):
    """Single stage in the dataset production plan."""

    name: str
    objective: str
    expected_output: str


class PlannerOutput(BaseModel):
    """Structured output produced by the Planner agent."""

    needs_clarification: bool = False
    clarification_questions: list[str] = Field(default_factory=list)
    recommended_schema_id: str | None = None
    recommended_schema_version: str = "v1"
    recommended_template_id: str | None = None
    stages: list[PlanStage] = Field(default_factory=list)
    acceptance_criteria: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    human_approval_points: list[str] = Field(default_factory=list)


class PlannerAgent(BaseAgent[PlannerOutput]):
    """Agent 1: Converts user dataset specifications into actionable plans."""

    agent_name = AgentName.PLANNER
    description = "Converts dataset specifications into structured execution plans."
    uses_llm = True
    prompt_version = "v1"
    capabilities = ["specification_analysis", "clarification_detection", "plan_generation"]

    async def execute(
        self,
        agent_input: BaseModel,
        context: AgentExecutionContext,
    ) -> AgentResult[PlannerOutput]:
        started_at = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        data = PlannerInput.model_validate(agent_input.model_dump())

        # Never invent missing critical requirements.
        missing_questions: list[str] = []
        if not data.description.strip():
            missing_questions.append("Provide a clear dataset description and intended use case.")
        if data.target_size is None and not data.human_clarification:
            missing_questions.append("Specify target_size (number of records) for the dataset.")

        if missing_questions:
            return AgentResult[PlannerOutput](
                agent_name=self.agent_name,
                status=AgentExecutionStatus.NEEDS_CLARIFICATION,
                input_summary={
                    "dataset_name": data.dataset_name,
                    "dataset_type": data.dataset_type,
                },
                output=PlannerOutput(
                    needs_clarification=True,
                    clarification_questions=missing_questions,
                ),
                warnings=["Missing critical specification details; clarification required."],
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                prompt_version=self.prompt_version,
            )

        if context.template_registry is not None and data.template_id:
            context.template_registry.validate_compatibility(
                template_id=data.template_id,
                dataset_type=data.dataset_type,
            )

        if context.model_router is None or context.prompt_registry is None:
            return AgentResult[PlannerOutput](
                agent_name=self.agent_name,
                status=AgentExecutionStatus.FAILED,
                input_summary={"dataset_name": data.dataset_name},
                errors=["ModelRouter and PromptRegistry are required for PlannerAgent"],
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                prompt_version=self.prompt_version,
            )

        rendered = context.prompt_registry.render(
            self.agent_name.value,
            version=self.prompt_version or "v1",
            variables={
                "project_name": data.project_name,
                "dataset_name": data.dataset_name,
                "dataset_type": data.dataset_type,
                "description": data.description,
                "target_size": data.target_size or "unspecified",
            },
        )

        try:
            llm_res = await context.model_router.route(
                LLMRequest(
                    system_message=rendered.system_prompt,
                    user_message=rendered.user_prompt,
                    task_type=TaskType.RESEARCH,
                    metadata={"agent": self.agent_name.value},
                ),
                structured=True,
            )
        except LLMError as exc:
            return AgentResult[PlannerOutput](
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
        output = PlannerOutput.model_validate(
            {
                "needs_clarification": bool(parsed.get("needs_clarification", False)),
                "clarification_questions": parsed.get("clarification_questions", []),
                "recommended_schema_id": parsed.get("recommended_schema_id")
                or data.schema_id
                or data.dataset_type,
                "recommended_schema_version": data.schema_version,
                "recommended_template_id": parsed.get("recommended_template_id")
                or data.template_id
                or data.dataset_type,
                "stages": parsed.get("stages", []),
                "acceptance_criteria": parsed.get("acceptance_criteria", []),
                "risks": parsed.get("risks", []),
                "human_approval_points": parsed.get("human_approval_points", []),
            }
        )

        status = (
            AgentExecutionStatus.NEEDS_CLARIFICATION
            if output.needs_clarification
            else AgentExecutionStatus.SUCCESS
        )
        return AgentResult[PlannerOutput](
            agent_name=self.agent_name,
            status=status,
            input_summary={"dataset_name": data.dataset_name, "dataset_type": data.dataset_type},
            output=output,
            started_at=started_at,
            completed_at=datetime.now(timezone.utc),
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            model_provider=llm_res.provider.value,
            model_name=llm_res.model,
            prompt_version=rendered.version,
            usage_metadata=llm_res.usage.model_dump(),
        )
