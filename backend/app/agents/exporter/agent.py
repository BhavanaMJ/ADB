"""Exporter agent: prepares export handoff manifest after prerequisite verification."""

import json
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


class ExporterInput(BaseModel):
    """Input contract for the Exporter agent."""

    project_slug: str = Field(min_length=1)
    dataset_name: str = Field(min_length=1)
    schema_id: str = Field(min_length=1)
    schema_version: str = "v1"
    record_count: int = Field(ge=0)
    validation_passed: bool = False
    review_status: str = "blocked"
    blocking_issues: list[str] = Field(default_factory=list)


class ExporterOutput(BaseModel):
    """Phase 2 export handoff manifest metadata (never marks commercial readiness)."""

    handoff_ready: bool
    manifest_path: str | None = None
    missing_prerequisites: list[str] = Field(default_factory=list)
    commercial_ready: bool = False
    handoff_note: str


class ExporterAgent(BaseAgent[ExporterOutput]):
    """Agent 8: Verifies blocking prerequisites and prepares export handoff manifest."""

    agent_name = AgentName.EXPORTER
    description = "Prepares export handoff manifest when all blocking prerequisites pass."
    uses_llm = False
    prompt_version = "v1"
    capabilities = ["export_handoff", "prerequisite_gate", "manifest_generation"]

    async def execute(
        self,
        agent_input: BaseModel,
        context: AgentExecutionContext,
    ) -> AgentResult[ExporterOutput]:
        started_at = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        data = ExporterInput.model_validate(agent_input.model_dump())

        missing: list[str] = []
        if data.record_count == 0:
            missing.append("No candidate records available for export.")
        if not data.validation_passed:
            missing.append("Structural validation has not passed.")
        if data.review_status not in ("passed", "passed_with_warnings"):
            missing.append(f"Reviewer status {data.review_status!r} blocks export handoff.")
        if data.blocking_issues:
            missing.extend(data.blocking_issues)

        if missing:
            return AgentResult[ExporterOutput](
                agent_name=self.agent_name,
                status=AgentExecutionStatus.BLOCKED,
                input_summary={
                    "project_slug": data.project_slug,
                    "record_count": data.record_count,
                },
                output=ExporterOutput(
                    handoff_ready=False,
                    missing_prerequisites=missing,
                    commercial_ready=False,
                    handoff_note="Export handoff blocked due to unmet prerequisites.",
                ),
                errors=missing,
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                prompt_version=self.prompt_version,
            )

        manifest_rel = "07_packaging/export_handoff_manifest.json"
        if context.storage_service is not None:
            manifest_payload = {
                "project_slug": data.project_slug,
                "dataset_name": data.dataset_name,
                "schema_id": data.schema_id,
                "schema_version": data.schema_version,
                "record_count": data.record_count,
                "review_status": data.review_status,
                "commercial_ready": False,
                "prepared_at": datetime.now(timezone.utc).isoformat(),
            }
            context.storage_service.save_file(
                data.project_slug,
                manifest_rel,
                json.dumps(manifest_payload, indent=2),
                overwrite=True,
            )

        return AgentResult[ExporterOutput](
            agent_name=self.agent_name,
            status=AgentExecutionStatus.SUCCESS,
            input_summary={"project_slug": data.project_slug, "record_count": data.record_count},
            output=ExporterOutput(
                handoff_ready=True,
                manifest_path=manifest_rel,
                commercial_ready=False,
                handoff_note=(
                    "Export handoff manifest prepared; packaging formats belong to Phase 3."
                ),
            ),
            started_at=started_at,
            completed_at=datetime.now(timezone.utc),
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            prompt_version=self.prompt_version,
        )
