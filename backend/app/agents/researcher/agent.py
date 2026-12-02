"""Researcher agent: evaluates configured sources, provenance, and licensing gaps."""

import time
from datetime import datetime, timezone

from pydantic import BaseModel, Field

from app.agents.base import (
    AgentExecutionContext,
    AgentExecutionStatus,
    AgentName,
    AgentResult,
    BaseAgent,
)
from app.llm import LLMError, LLMRequest, TaskType


class ResearcherInput(BaseModel):
    """Input contract for the Researcher agent."""

    dataset_name: str = Field(min_length=1)
    dataset_type: str = Field(min_length=1)
    description: str = Field(min_length=1)
    configured_sources: list[str] = Field(default_factory=list)


class ResearchSourceRecord(BaseModel):
    """Documented source record with provenance and licensing notes."""

    name: str
    identifier: str
    license_status: str = "unverified"
    suitability: str
    notes: str = ""


class ResearcherOutput(BaseModel):
    """Structured research report without fabricated URLs or legal claims."""

    sources: list[ResearchSourceRecord] = Field(default_factory=list)
    unresolved_licensing_questions: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


class ResearcherAgent(BaseAgent[ResearcherOutput]):
    """Agent 2: Evaluates configured source material and records provenance gaps."""

    agent_name = AgentName.RESEARCHER
    description = "Gathers and documents source suitability, provenance, and licensing gaps."
    uses_llm = True
    prompt_version = "v1"
    capabilities = ["source_evaluation", "provenance_tracking", "licensing_gap_analysis"]

    async def execute(
        self,
        agent_input: BaseModel,
        context: AgentExecutionContext,
    ) -> AgentResult[ResearcherOutput]:
        started_at = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        data = ResearcherInput.model_validate(agent_input.model_dump())

        if context.model_router is None or context.prompt_registry is None:
            return AgentResult[ResearcherOutput](
                agent_name=self.agent_name,
                status=AgentExecutionStatus.FAILED,
                input_summary={"dataset_name": data.dataset_name},
                errors=["No research LLM provider configured"],
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                prompt_version=self.prompt_version,
            )

        rendered = context.prompt_registry.render(
            self.agent_name.value,
            version=self.prompt_version or "v1",
            variables={
                "dataset_name": data.dataset_name,
                "dataset_type": data.dataset_type,
                "description": data.description,
                "configured_sources": ", ".join(data.configured_sources) or "none configured",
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
            return AgentResult[ResearcherOutput](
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
        output = ResearcherOutput.model_validate(
            {
                "sources": parsed.get("sources", []),
                "unresolved_licensing_questions": parsed.get(
                    "unresolved_licensing_questions", []
                ),
                "gaps": parsed.get("gaps", []),
            }
        )

        warnings: list[str] = []
        if not data.configured_sources:
            warnings.append("No external sources configured; relying on synthetic specification.")
        if output.unresolved_licensing_questions:
            warnings.append("Unresolved licensing questions require human verification.")

        status = (
            AgentExecutionStatus.PASSED_WITH_WARNINGS
            if warnings
            else AgentExecutionStatus.SUCCESS
        )
        return AgentResult[ResearcherOutput](
            agent_name=self.agent_name,
            status=status,
            input_summary={
                "dataset_name": data.dataset_name,
                "configured_sources_count": len(data.configured_sources),
            },
            output=output,
            warnings=warnings,
            started_at=started_at,
            completed_at=datetime.now(timezone.utc),
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            model_provider=llm_res.provider.value,
            model_name=llm_res.model,
            prompt_version=rendered.version,
            usage_metadata=llm_res.usage.model_dump(),
        )
