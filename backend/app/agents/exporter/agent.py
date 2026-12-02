"""Exporter agent: verifies gates and executes JSONL/Parquet/HF/Review exports."""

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
from app.core.config import get_settings
from app.exporting import ExportEngineError, ExportFormat, ExportService
from app.storage import workflow_artifact_prefix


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
    project_id: str = "standalone"
    workflow_id: str = "standalone"
    dataset_type: str | None = None
    dataset_version: int = 1
    description: str = ""
    records: list[dict[str, Any]] | None = None
    formats: list[ExportFormat] | None = None
    splits: dict[str, list[dict[str, Any]]] | None = None
    validation_summary: dict[str, Any] | None = None
    deduplication_summary: dict[str, Any] | None = None
    benchmark_summary: dict[str, Any] | None = None
    split_summary: dict[str, Any] | None = None
    provenance_summary: dict[str, Any] | None = None
    configured_sources: list[str] = Field(default_factory=list)


class ExporterOutput(BaseModel):
    """Verified export manifest, dataset card, and ChatGPT review package summary."""

    handoff_ready: bool
    manifest_path: str | None = None
    dataset_card_path: str | None = None
    review_package_path: str | None = None
    review_package_checksum: str | None = None
    exported_files: list[dict[str, Any]] = Field(default_factory=list)
    missing_prerequisites: list[str] = Field(default_factory=list)
    commercial_ready: bool = False
    release_ready: bool = False
    handoff_note: str


class ExporterAgent(BaseAgent[ExporterOutput]):
    """Agent 8: Verifies blocking gates and generates verified multi-format exports."""

    agent_name = AgentName.EXPORTER
    description = (
        "Verifies validation/review gates and generates JSONL, Parquet, Hugging Face, "
        "dataset cards, manifests, and ChatGPT review packages."
    )
    uses_llm = False
    prompt_version = "v1"
    capabilities = [
        "export_handoff",
        "prerequisite_gate",
        "jsonl_export",
        "parquet_export",
        "huggingface_export",
        "dataset_card_generation",
        "review_package_generation",
        "manifest_generation",
    ]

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
            missing.append(f"Reviewer status {data.review_status!r} blocks export.")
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
                    release_ready=False,
                    handoff_note="Export blocked due to unmet prerequisites.",
                ),
                errors=missing,
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                prompt_version=self.prompt_version,
            )

        # Full Phase 3 export when records, storage, and schema registry are available
        if (
            data.records is not None
            and context.storage_service is not None
            and context.schema_registry is not None
        ):
            try:
                schema = context.schema_registry.load_schema(
                    data.schema_id, version=data.schema_version
                )
                settings = get_settings()
                export_service = ExportService()
                result = export_service.export_dataset(
                    storage=context.storage_service,
                    project_id=data.project_id,
                    project_slug=data.project_slug,
                    workflow_id=data.workflow_id,
                    dataset_name=data.dataset_name,
                    dataset_type=data.dataset_type or data.schema_id,
                    dataset_version=data.dataset_version,
                    description=data.description,
                    schema=schema,
                    records=data.records,
                    formats=data.formats,
                    splits=data.splits,
                    validation_summary=data.validation_summary,
                    deduplication_summary=data.deduplication_summary,
                    benchmark_summary=data.benchmark_summary,
                    split_summary=data.split_summary,
                    provenance_summary=data.provenance_summary,
                    configured_sources=data.configured_sources,
                    max_export_size_bytes=settings.max_export_size_bytes,
                    max_review_package_size_bytes=settings.max_review_package_size_bytes,
                )
            except ExportEngineError as exc:
                return AgentResult[ExporterOutput](
                    agent_name=self.agent_name,
                    status=AgentExecutionStatus.FAILED,
                    input_summary={
                        "project_slug": data.project_slug,
                        "record_count": len(data.records),
                    },
                    errors=[str(exc)],
                    started_at=started_at,
                    completed_at=datetime.now(timezone.utc),
                    duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                    prompt_version=self.prompt_version,
                )

            return AgentResult[ExporterOutput](
                agent_name=self.agent_name,
                status=AgentExecutionStatus.SUCCESS,
                input_summary={
                    "project_slug": data.project_slug,
                    "record_count": len(data.records),
                },
                output=ExporterOutput(
                    handoff_ready=True,
                    manifest_path=result.manifest_path,
                    dataset_card_path=result.dataset_card_path,
                    review_package_path=result.review_package_path,
                    review_package_checksum=result.review_package_checksum,
                    exported_files=[f.model_dump(mode="json") for f in result.files],
                    commercial_ready=False,
                    release_ready=False,
                    handoff_note=(
                        "Verified JSONL, Parquet, Hugging Face, dataset card, and "
                        "ChatGPT review package generated."
                    ),
                ),
                started_at=started_at,
                completed_at=datetime.now(timezone.utc),
                duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                prompt_version=self.prompt_version,
            )

        # Lightweight handoff manifest fallback when invoked without full records
        prefix = workflow_artifact_prefix(data.workflow_id)
        manifest_rel = f"{prefix}07_packaging/export_handoff_manifest.json"
        if context.storage_service is not None:
            manifest_payload = {
                "project_slug": data.project_slug,
                "workflow_id": data.workflow_id,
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
            input_summary={
                "project_slug": data.project_slug,
                "record_count": data.record_count,
            },
            output=ExporterOutput(
                handoff_ready=True,
                manifest_path=manifest_rel,
                commercial_ready=False,
                release_ready=False,
                handoff_note="Export handoff manifest prepared.",
            ),
            started_at=started_at,
            completed_at=datetime.now(timezone.utc),
            duration_ms=round((time.perf_counter() - t0) * 1000.0, 2),
            prompt_version=self.prompt_version,
        )
