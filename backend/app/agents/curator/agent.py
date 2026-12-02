"""Curator agent: normalizes records, runs deduplication, and maintains audit trails."""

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
from app.validators import DeduplicationConfig, DuplicateDetector


class CuratorInput(BaseModel):
    """Input contract for the Curator agent."""

    dataset_type: str = Field(min_length=1)
    records: list[dict[str, Any]] = Field(default_factory=list)
    project_slug: str | None = None
    project_id: str = "standalone"
    workflow_id: str = "standalone"
    dataset_name: str = "dataset"
    quarantine_duplicates: bool = False
    deduplication_config: DeduplicationConfig = Field(default_factory=DeduplicationConfig)


class CurationAuditEntry(BaseModel):
    """Traceable record modification entry."""

    record_id: str
    field: str
    original_value: Any
    new_value: Any
    reason: str
    stage: str = "curator"


class CuratorOutput(BaseModel):
    """Structured curation and deduplication output preserving audit history."""

    curated_records: list[dict[str, Any]] = Field(default_factory=list)
    accepted_records: list[dict[str, Any]] = Field(default_factory=list)
    rejected_records: list[dict[str, Any]] = Field(default_factory=list)
    original_count: int = Field(ge=0)
    curated_count: int = Field(ge=0)
    duplicate_record_ids: list[str] = Field(default_factory=list)
    audit_trail: list[CurationAuditEntry] = Field(default_factory=list)
    deduplication_summary: dict[str, Any] = Field(default_factory=dict)
    artifact_paths: dict[str, str] = Field(default_factory=dict)


class CuratorAgent(BaseAgent[CuratorOutput]):
    """Agent 4: Normalizes formatting and runs deterministic deduplication."""

    agent_name = AgentName.CURATOR
    description = (
        "Normalizes candidate records, runs deduplication, and preserves audit trails."
    )
    uses_llm = False
    prompt_version = "v1"
    capabilities = ["normalization", "duplicate_detection", "deduplication", "audit_trail"]

    async def execute(
        self,
        agent_input: BaseModel,
        context: AgentExecutionContext,
    ) -> AgentResult[CuratorOutput]:
        started_at = datetime.now(timezone.utc)
        t0 = time.perf_counter()
        data = CuratorInput.model_validate(agent_input.model_dump())

        if not data.records:
            return AgentResult[CuratorOutput](
                agent_name=self.agent_name,
                status=AgentExecutionStatus.FAILED,
                input_summary={"record_count": 0},
                errors=["Curator received zero records"],
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                prompt_version=self.prompt_version,
            )

        normalized_records: list[dict[str, Any]] = []
        audit_trail: list[CurationAuditEntry] = []

        for idx, raw_record in enumerate(data.records, start=1):
            record = dict(raw_record)
            record_id = str(record.get("record_id") or f"curated-{idx}")
            if "record_id" not in record:
                record["record_id"] = record_id
                audit_trail.append(
                    CurationAuditEntry(
                        record_id=record_id,
                        field="record_id",
                        original_value=None,
                        new_value=record_id,
                        reason="Assigned missing stable record_id",
                    )
                )

            for key, value in list(record.items()):
                if isinstance(value, str):
                    normalized = " ".join(value.split())
                    if normalized != value:
                        record[key] = normalized
                        audit_trail.append(
                            CurationAuditEntry(
                                record_id=record_id,
                                field=key,
                                original_value=value,
                                new_value=normalized,
                                reason="Normalized whitespace",
                            )
                        )
            normalized_records.append(record)

        detector = DuplicateDetector()
        dedup_report = detector.run(
            normalized_records,
            workflow_id=data.workflow_id,
            project_id=data.project_id,
            dataset_name=data.dataset_name,
            config=data.deduplication_config,
        )

        artifact_paths: dict[str, str] = {}
        if context.storage_service is not None and data.project_slug:
            artifact_paths = detector.persist_report(
                context.storage_service,
                data.project_slug,
                dedup_report,
            )

        duplicate_ids = [
            entry.record_id
            for entry in dedup_report.audit_entries
            if entry.action == "quarantined_duplicate"
        ]
        output_records = (
            dedup_report.accepted_records if data.quarantine_duplicates else normalized_records
        )

        warnings: list[str] = []
        if duplicate_ids:
            warnings.append(
                f"Detected {len(duplicate_ids)} duplicate record(s) "
                f"(quarantined={data.quarantine_duplicates})"
            )
        if dedup_report.metrics.near_duplicate_candidate_count > 0:
            warnings.append(
                f"Flagged {dedup_report.metrics.near_duplicate_candidate_count} "
                "potential near-duplicate record(s) for review"
            )

        status = (
            AgentExecutionStatus.PASSED_WITH_WARNINGS
            if warnings
            else AgentExecutionStatus.SUCCESS
        )
        return AgentResult[CuratorOutput](
            agent_name=self.agent_name,
            status=status,
            input_summary={"record_count": len(data.records), "dataset_type": data.dataset_type},
            output=CuratorOutput(
                curated_records=output_records,
                accepted_records=dedup_report.accepted_records,
                rejected_records=dedup_report.rejected_records,
                original_count=len(data.records),
                curated_count=len(output_records),
                duplicate_record_ids=duplicate_ids,
                audit_trail=audit_trail,
                deduplication_summary=dedup_report.metrics.model_dump(),
                artifact_paths=artifact_paths,
            ),
            warnings=warnings,
            started_at=started_at,
            completed_at=datetime.now(timezone.utc),
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            prompt_version=self.prompt_version,
        )
