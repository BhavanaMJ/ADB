"""Researcher agent: grounds source evaluation strictly in configured inputs."""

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


class ResearcherInput(BaseModel):
    """Input contract for the Researcher agent."""

    dataset_name: str = Field(min_length=1)
    dataset_type: str = Field(min_length=1)
    description: str = Field(min_length=1)
    configured_sources: list[str] = Field(default_factory=list)
    acquired_sources: list[dict[str, Any]] = Field(default_factory=list)
    retrieval_configured: bool = False


class ResearchSourceRecord(BaseModel):
    """Documented source record strictly tied to a configured source."""

    configured_identifier: str
    name: str
    identifier: str
    retrieval_status: str = "not_retrieved"
    license_status: str = "unverified"
    suitability: str
    notes: str = ""


class ResearcherOutput(BaseModel):
    """Structured research report without fabricated URLs, timestamps, or legal claims."""

    retrieval_performed: bool = False
    sources: list[ResearchSourceRecord] = Field(default_factory=list)
    rejected_unconfigured_sources: list[str] = Field(default_factory=list)
    unresolved_licensing_questions: list[str] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)


class ResearcherAgent(BaseAgent[ResearcherOutput]):
    """Agent 2: Evaluates configured source material without fabricating external evidence."""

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
        configured_lookup = {s.strip(): s.strip() for s in data.configured_sources if s.strip()}
        raw_sources = parsed.get("sources") or []

        accepted_sources: list[ResearchSourceRecord] = []
        rejected_sources: list[str] = []

        if isinstance(raw_sources, list):
            for item in raw_sources:
                if not isinstance(item, dict):
                    continue
                candidate_id = str(
                    item.get("configured_identifier")
                    or item.get("identifier")
                    or item.get("name")
                    or ""
                ).strip()
                if not candidate_id or candidate_id not in configured_lookup:
                    rejected_sources.append(candidate_id or "<unnamed>")
                    continue

                matched = configured_lookup[candidate_id]
                # Never trust LLM claims of retrieval or legal license verification.
                accepted_sources.append(
                    ResearchSourceRecord(
                        configured_identifier=matched,
                        name=str(item.get("name") or matched),
                        identifier=matched,
                        retrieval_status="not_retrieved",
                        license_status="unverified",
                        suitability=str(item.get("suitability") or "unknown"),
                        notes=str(item.get("notes") or ""),
                    )
                )

        unresolved = list(parsed.get("unresolved_licensing_questions") or [])
        gaps = list(parsed.get("gaps") or [])
        warnings: list[str] = []

        # Incorporate ONLY worker-verified persisted acquisition records.
        persisted_records: list[ResearchSourceRecord] = []
        for acq in data.acquired_sources:
            if not isinstance(acq, dict) or acq.get("verified_persisted") is not True:
                continue
            prov_id = str(acq.get("provider_item_id") or "").strip()
            source_item_id = str(acq.get("source_item_id") or "").strip()
            acq_run_id = str(acq.get("acquisition_run_id") or "").strip()
            checksum = str(acq.get("file_checksum") or acq.get("sha256") or "").strip()
            provider_name = str(acq.get("provider") or "").strip()
            if not (prov_id and source_item_id and acq_run_id and checksum and provider_name):
                continue
            lic_status = str(acq.get("license_evidence_status") or "unknown")
            persisted_records.append(
                ResearchSourceRecord(
                    configured_identifier=f"{provider_name}:{prov_id}",
                    name=str(acq.get("title") or prov_id),
                    identifier=prov_id,
                    retrieval_status="acquired",
                    license_status=lic_status,
                    suitability="persisted_acquired_source",
                    notes=(
                        f"provider={provider_name}; sha256={acq.get('file_checksum')}; "
                        f"source_url={acq.get('source_page_url')}"
                    ),
                )
            )
            if acq.get("rights_review_required", True) or lic_status in (
                "unknown",
                "conflicting",
            ):
                unresolved.append(
                    f"Rights review required for {provider_name}:{prov_id} "
                    f"(license_evidence_status={lic_status})."
                )

        combined_sources = persisted_records + accepted_sources
        retrieval_performed = len(persisted_records) > 0

        if not retrieval_performed and not data.retrieval_configured:
            warnings.append(
                "Source retrieval capability is not configured; "
                "source retrieval and verification were not performed."
            )
        if not data.configured_sources and not persisted_records:
            warnings.append("No external sources configured; relying on synthetic specification.")
        if rejected_sources:
            warnings.append(
                f"Rejected {len(rejected_sources)} unconfigured source(s) returned by model: "
                f"{', '.join(rejected_sources)}"
            )
        if unresolved or combined_sources:
            warnings.append("Source licenses remain unverified without independent legal evidence.")

        output = ResearcherOutput(
            retrieval_performed=retrieval_performed,
            sources=combined_sources,
            rejected_unconfigured_sources=rejected_sources,
            unresolved_licensing_questions=unresolved,
            gaps=gaps,
        )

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
