"""Benchmarker agent: Phase 2 evaluation handoff contract (Phase 3 deferred)."""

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


class BenchmarkerInput(BaseModel):
    """Input contract for the Benchmarker agent."""

    dataset_name: str = Field(min_length=1)
    dataset_type: str = Field(min_length=1)
    record_count: int = Field(ge=0)
    requested_methods: list[str] = Field(default_factory=list)


class BenchmarkerOutput(BaseModel):
    """Phase 2 evaluation handoff metadata without fabricated scores."""

    readiness: str
    record_count: int = Field(ge=0)
    missing_prerequisites: list[str] = Field(default_factory=list)
    unsupported_methods: list[str] = Field(default_factory=list)
    handoff_note: str


class BenchmarkerAgent(BaseAgent[BenchmarkerOutput]):
    """Agent 7: Prepares Phase 2 evaluation handoff without fabricating scores."""

    agent_name = AgentName.BENCHMARKER
    description = "Prepares evaluation handoff metadata (full benchmarking deferred to Phase 3)."
    uses_llm = False
    prompt_version = "v1"
    capabilities = ["evaluation_handoff", "prerequisite_check"]

    async def execute(
        self,
        agent_input: BaseModel,
        _context: AgentExecutionContext,
    ) -> AgentResult[BenchmarkerOutput]:
        started_at = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        data = BenchmarkerInput.model_validate(agent_input.model_dump())

        missing: list[str] = []
        if data.record_count == 0:
            missing.append("Dataset has zero records available for benchmarking.")

        if data.requested_methods:
            return AgentResult[BenchmarkerOutput](
                agent_name=self.agent_name,
                status=AgentExecutionStatus.UNSUPPORTED,
                input_summary={
                    "dataset_name": data.dataset_name,
                    "record_count": data.record_count,
                },
                output=BenchmarkerOutput(
                    readiness="deferred_to_phase_3",
                    record_count=data.record_count,
                    missing_prerequisites=missing,
                    unsupported_methods=list(data.requested_methods),
                    handoff_note="Automated benchmark execution is deferred to Phase 3.",
                ),
                warnings=["Requested benchmark methods are not yet implemented in Phase 2."],
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                prompt_version=self.prompt_version,
            )

        readiness = "handoff_ready" if not missing else "not_ready"
        return AgentResult[BenchmarkerOutput](
            agent_name=self.agent_name,
            status=(
                AgentExecutionStatus.PASSED_WITH_WARNINGS
                if missing
                else AgentExecutionStatus.SUCCESS
            ),
            input_summary={"dataset_name": data.dataset_name, "record_count": data.record_count},
            output=BenchmarkerOutput(
                readiness=readiness,
                record_count=data.record_count,
                missing_prerequisites=missing,
                handoff_note=(
                    "Evaluation handoff prepared; full benchmark suite belongs to Phase 3."
                ),
            ),
            warnings=missing,
            started_at=started_at,
            completed_at=datetime.now(timezone.utc),
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            prompt_version=self.prompt_version,
        )
