"""Curator agent: normalizes records and maintains a traceable audit trail."""

import json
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


class CuratorInput(BaseModel):
    """Input contract for the Curator agent."""

    dataset_type: str = Field(min_length=1)
    records: list[dict[str, Any]] = Field(default_factory=list)


class CurationAuditEntry(BaseModel):
    """Traceable record modification entry."""

    record_id: str
    field: str
    original_value: Any
    new_value: Any
    reason: str
    stage: str = "curator"


class CuratorOutput(BaseModel):
    """Structured curation output preserving all original records and audit history."""

    curated_records: list[dict[str, Any]] = Field(default_factory=list)
    original_count: int = Field(ge=0)
    curated_count: int = Field(ge=0)
    duplicate_record_ids: list[str] = Field(default_factory=list)
    audit_trail: list[CurationAuditEntry] = Field(default_factory=list)


class CuratorAgent(BaseAgent[CuratorOutput]):
    """Agent 4: Normalizes formatting and flags duplicates without deleting records."""

    agent_name = AgentName.CURATOR
    description = "Normalizes candidate records, flags duplicates, and preserves audit trails."
    uses_llm = False
    prompt_version = "v1"
    capabilities = ["normalization", "duplicate_detection", "audit_trail"]

    async def execute(
        self,
        agent_input: BaseModel,
        _context: AgentExecutionContext,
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

        curated_records: list[dict[str, Any]] = []
        audit_trail: list[CurationAuditEntry] = []
        seen_fingerprints: set[str] = set()
        duplicate_ids: list[str] = []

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

            fingerprint_source = {k: v for k, v in record.items() if k != "record_id"}
            fingerprint = json.dumps(fingerprint_source, sort_keys=True, ensure_ascii=False)
            if fingerprint in seen_fingerprints:
                duplicate_ids.append(record_id)
            else:
                seen_fingerprints.add(fingerprint)

            curated_records.append(record)

        warnings: list[str] = []
        if duplicate_ids:
            warnings.append(
                f"Flagged {len(duplicate_ids)} exact duplicate record(s) without deletion"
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
                curated_records=curated_records,
                original_count=len(data.records),
                curated_count=len(curated_records),
                duplicate_record_ids=duplicate_ids,
                audit_trail=audit_trail,
            ),
            warnings=warnings,
            started_at=started_at,
            completed_at=datetime.now(timezone.utc),
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            prompt_version=self.prompt_version,
        )
