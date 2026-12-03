"""Service layer orchestrating Phase 8 Dataset Intelligence and targeted regeneration."""

import csv
import hashlib
import io
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agents.base import AgentExecutionContext
from app.core.config import Settings, get_settings
from app.database.models.dataset_artifact import ArtifactType, DatasetArtifact
from app.database.models.dataset_spec import DatasetSpecification
from app.database.models.project import Project
from app.database.models.workflow_run import WorkflowRun
from app.intelligence.coverage_analyzer import CoverageAnalyzer
from app.intelligence.exceptions import (
    IntelligenceExecutionError,
    IntelligenceNotFoundError,
)
from app.intelligence.models import (
    AnalyzeIntelligenceRequest,
    DatasetIntelligenceReport,
    IntelligenceFinding,
    RegenerationOutcome,
    SpecDiagnosticReport,
    TargetedRegenerationRequest,
)
from app.intelligence.regeneration import TargetedRegenerator
from app.intelligence.spec_analyzer import SpecIntelligenceAnalyzer, resolve_modality
from app.intelligence.tabular_analyzer import TabularIntelligenceAnalyzer
from app.intelligence.text_analyzer import TextIntelligenceAnalyzer
from app.llm import ModelRouter, get_model_router
from app.registries import DatasetSchemaDefinition, PromptRegistry, SchemaRegistry
from app.storage import StorageService, workflow_artifact_prefix


def _parse_records_bytes(raw: bytes, filename: str) -> list[dict[str, Any]]:
    lower = filename.lower()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise IntelligenceExecutionError(f"Dataset file {filename!r} is not valid UTF-8.") from exc
    if lower.endswith(".jsonl") or lower.endswith(".ndjson"):
        rows: list[dict[str, Any]] = []
        for idx, line in enumerate(text.splitlines(), start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError as exc:
                raise IntelligenceExecutionError(
                    f"Malformed JSON on line {idx} of {filename!r}."
                ) from exc
            if not isinstance(obj, dict):
                raise IntelligenceExecutionError(
                    f"Record on line {idx} of {filename!r} must be a JSON object."
                )
            rows.append(obj)
        return rows
    if lower.endswith(".json"):
        try:
            parsed = json.loads(text)
        except json.JSONDecodeError as exc:
            raise IntelligenceExecutionError(f"Malformed JSON in {filename!r}.") from exc
        items: list[Any] | None = None
        if isinstance(parsed, list):
            items = parsed
        elif isinstance(parsed, dict) and isinstance(parsed.get("records"), list):
            items = parsed["records"]
        if items is None:
            raise IntelligenceExecutionError("JSON artifact must contain a list of record objects.")
        for idx, item in enumerate(items):
            if not isinstance(item, dict):
                raise IntelligenceExecutionError(
                    f"Entry at index {idx} of {filename!r} must be a JSON object."
                )
        return list(items)
    if lower.endswith(".csv"):
        reader = csv.DictReader(io.StringIO(text))
        return [dict(row) for row in reader]
    raise IntelligenceExecutionError(
        f"Unsupported dataset file format for intelligence analysis: {filename!r}"
    )


class DatasetIntelligenceService:
    """Coordinates specification diagnostics, text/tabular intelligence, and regeneration."""

    def __init__(
        self,
        *,
        db: Session | None = None,
        storage: StorageService | None = None,
        settings: Settings | None = None,
        model_router: ModelRouter | None = None,
    ) -> None:
        self._db = db
        self._storage = storage
        self._settings = settings or get_settings()
        self._model_router = model_router
        self._spec_analyzer = SpecIntelligenceAnalyzer()
        self._text_analyzer = TextIntelligenceAnalyzer()
        self._tabular_analyzer = TabularIntelligenceAnalyzer()
        self._coverage_analyzer = CoverageAnalyzer()
        self._regenerator = TargetedRegenerator()

    def _require_db(self) -> Session:
        if self._db is None:
            raise IntelligenceExecutionError("Database session is required for this operation.")
        return self._db

    def _require_storage(self) -> StorageService:
        if self._storage is None:
            raise IntelligenceExecutionError("StorageService is required for this operation.")
        return self._storage

    def _get_project_and_spec(
        self, project_id: uuid.UUID, specification_id: str
    ) -> tuple[Project, DatasetSpecification]:
        db = self._require_db()
        project = db.get(Project, project_id)
        if project is None:
            raise IntelligenceNotFoundError(f"Project {project_id} not found.")
        try:
            spec_uuid = uuid.UUID(specification_id)
        except ValueError as exc:
            raise IntelligenceNotFoundError(
                f"Invalid specification_id: {specification_id!r}"
            ) from exc
        spec = db.get(DatasetSpecification, spec_uuid)
        if spec is None or spec.project_id != project_id:
            raise IntelligenceNotFoundError(
                f"Specification {specification_id} not found in project {project_id}."
            )
        return project, spec

    def _load_records(
        self,
        *,
        project: Project,
        workflow_run_id: str | None,
        dataset_artifact_id: str | None,
        inline_records: list[dict[str, Any]] | None,
    ) -> tuple[list[dict[str, Any]], uuid.UUID | None, uuid.UUID | None]:
        db = self._require_db()
        resolved_wf_id: uuid.UUID | None = None
        resolved_art_id: uuid.UUID | None = None

        if workflow_run_id:
            try:
                resolved_wf_id = uuid.UUID(workflow_run_id)
            except ValueError as exc:
                raise IntelligenceNotFoundError(
                    f"Invalid workflow_run_id: {workflow_run_id!r}"
                ) from exc
            wf = db.get(WorkflowRun, resolved_wf_id)
            if wf is None or wf.project_id != project.id:
                raise IntelligenceNotFoundError(
                    f"WorkflowRun {workflow_run_id} not found in project {project.id}."
                )

        if inline_records is not None:
            return [dict(r) for r in inline_records], resolved_wf_id, resolved_art_id

        artifact: DatasetArtifact | None = None
        if dataset_artifact_id:
            try:
                art_uuid = uuid.UUID(dataset_artifact_id)
            except ValueError as exc:
                raise IntelligenceNotFoundError(
                    f"Invalid dataset_artifact_id: {dataset_artifact_id!r}"
                ) from exc
            artifact = db.get(DatasetArtifact, art_uuid)
            if artifact is None or artifact.project_id != project.id:
                raise IntelligenceNotFoundError(
                    f"Artifact {dataset_artifact_id} not found in project {project.id}."
                )
            resolved_art_id = artifact.id
            resolved_wf_id = resolved_wf_id or artifact.workflow_run_id
        elif resolved_wf_id is not None:
            artifacts = db.scalars(
                select(DatasetArtifact)
                .where(
                    DatasetArtifact.project_id == project.id,
                    DatasetArtifact.workflow_run_id == resolved_wf_id,
                    DatasetArtifact.artifact_type.in_(
                        [ArtifactType.PACKAGING, ArtifactType.GENERATION]
                    ),
                )
                .order_by(DatasetArtifact.version.desc(), DatasetArtifact.created_at.desc())
            ).all()
            for candidate in artifacts:
                if candidate.filename.lower().endswith((".jsonl", ".ndjson", ".json", ".csv")):
                    artifact = candidate
                    resolved_art_id = candidate.id
                    break

        if artifact is None:
            raise IntelligenceExecutionError(
                "No analyzable dataset records or JSONL/CSV/JSON artifact found."
            )

        raw = self._require_storage().read_file(project.slug, artifact.relative_path)
        records = _parse_records_bytes(raw, artifact.filename)
        return records, resolved_wf_id, resolved_art_id

    def run_spec_diagnostics_for_spec(
        self,
        *,
        spec: DatasetSpecification,
        schema: DatasetSchemaDefinition | None = None,
    ) -> SpecDiagnosticReport:
        """Run read-only pre-generation diagnostics on a DatasetSpecification instance."""
        resolved_schema = schema
        if resolved_schema is None:
            schema_reg = SchemaRegistry(self._settings.resolved_schemas_dir)
            schema_id = str((spec.schema_definition or {}).get("schema_id") or "")
            schema_ver = str((spec.schema_definition or {}).get("schema_version") or "v1")
            if schema_id:
                try:
                    resolved_schema = schema_reg.load_schema(schema_id, version=schema_ver)
                except Exception:
                    resolved_schema = None
        return self._spec_analyzer.analyze(spec, schema=resolved_schema)

    def run_spec_diagnostics(
        self, *, project_id: uuid.UUID, specification_id: str
    ) -> SpecDiagnosticReport:
        """Run read-only pre-generation diagnostics on a persisted specification."""
        _, spec = self._get_project_and_spec(project_id, specification_id)
        return self.run_spec_diagnostics_for_spec(spec=spec)

    def analyze_in_memory(
        self,
        *,
        spec: DatasetSpecification,
        records: list[dict[str, Any]],
        project_slug: str | None = None,
        workflow_run_id: str | None = None,
        dataset_artifact_id: str | None = None,
        schema: DatasetSchemaDefinition | None = None,
        report_version: int | None = None,
        near_duplicate_enabled: bool = True,
        near_duplicate_threshold: float = 0.80,
        semantic_similarity_enabled: bool = False,
        include_spec_diagnostics: bool = True,
        persist: bool = True,
    ) -> DatasetIntelligenceReport:
        """Analyze in-memory text/tabular records using the canonical Phase 8 pipeline."""
        modality = resolve_modality(spec.dataset_type, spec.schema_definition)
        findings: list[IntelligenceFinding] = []
        if include_spec_diagnostics:
            spec_diag = self.run_spec_diagnostics_for_spec(spec=spec, schema=schema)
            findings.extend(spec_diag.findings)

        checks_not_performed: list[str] = []
        limitations: list[str] = [
            "Phase 8 covers text and tabular datasets only.",
        ]

        text_summary = None
        tabular_summary = None
        duplicate_summary: dict[str, Any] = {}
        edge_cases: dict[str, int] | None = None

        if modality == "text":
            text_summary, text_findings, duplicate_summary = self._text_analyzer.analyze(
                records,
                spec=spec,
                near_duplicate_enabled=near_duplicate_enabled,
                near_duplicate_threshold=near_duplicate_threshold,
            )
            findings.extend(text_findings)
            edge_cases = text_summary.edge_case_counts
            if not semantic_similarity_enabled:
                checks_not_performed.append(
                    "LLM/embedding semantic similarity "
                    "(disabled; deterministic token Jaccard used)."
                )
            else:
                checks_not_performed.append(
                    "LLM/embedding semantic similarity "
                    "(requested, but not executed: deterministic token Jaccard used)."
                )
        else:
            tabular_summary, tab_findings, duplicate_summary = self._tabular_analyzer.analyze(
                records, spec=spec
            )
            findings.extend(tab_findings)
            checks_not_performed.append(
                "Text linguistic diversity & boilerplate checks "
                "(not applicable to tabular modality)."
            )

        coverage_analysis, cov_findings = self._coverage_analyzer.analyze(
            records, spec=spec, modality=modality, edge_case_counts=edge_cases
        )
        findings.extend(cov_findings)

        next_version = report_version
        if next_version is None:
            if self._db is not None and self._storage is not None:
                existing_reports = self.list_reports(project_id=spec.project_id)
                next_version = max((r.report_version for r in existing_reports), default=0) + 1
            else:
                next_version = 1

        report_id = str(uuid.uuid4())
        fingerprint_payload = {
            "specification_id": str(spec.id),
            "modality": modality,
            "records": records,
            "near_duplicate_enabled": near_duplicate_enabled,
            "near_duplicate_threshold": near_duplicate_threshold,
        }
        fingerprint = hashlib.sha256(
            json.dumps(fingerprint_payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()

        recommendations = list(
            dict.fromkeys(f.recommended_action for f in findings if f.recommended_action)
        )
        by_sev = {
            "error": sum(1 for f in findings if f.severity == "error"),
            "warning": sum(1 for f in findings if f.severity == "warning"),
            "info": sum(1 for f in findings if f.severity == "info"),
        }

        report = DatasetIntelligenceReport(
            report_id=report_id,
            report_version=next_version,
            project_id=str(spec.project_id),
            specification_id=str(spec.id),
            workflow_run_id=workflow_run_id,
            dataset_artifact_id=dataset_artifact_id,
            modality=modality,
            dataset_name=spec.dataset_name,
            dataset_type=spec.dataset_type,
            record_count=len(records),
            schema_summary=dict(spec.schema_definition or {}),
            findings=findings,
            findings_by_severity=by_sev,
            duplicate_summary=duplicate_summary,
            coverage_analysis=coverage_analysis,
            text_summary=text_summary,
            tabular_summary=tabular_summary,
            regeneration_outcomes=[],
            recommendations=recommendations,
            limitations=limitations,
            checks_not_performed=checks_not_performed,
            deterministic_fingerprint=fingerprint,
            generated_at=datetime.now(timezone.utc).isoformat(),
        )

        if persist and self._storage is not None and project_slug:
            wf_uuid: uuid.UUID | None = None
            if workflow_run_id:
                try:
                    wf_uuid = uuid.UUID(workflow_run_id)
                except ValueError:
                    wf_uuid = None
            self._persist_report_to_storage(
                project_id=spec.project_id,
                project_slug=project_slug,
                report=report,
                workflow_run_id=wf_uuid,
            )

        return report

    def analyze_and_persist(
        self, *, project_id: uuid.UUID, req: AnalyzeIntelligenceRequest
    ) -> DatasetIntelligenceReport:
        """Analyze text or tabular dataset records and persist a versioned report."""
        project, spec = self._get_project_and_spec(project_id, req.specification_id)
        records, resolved_wf_id, resolved_art_id = self._load_records(
            project=project,
            workflow_run_id=req.workflow_run_id,
            dataset_artifact_id=req.dataset_artifact_id,
            inline_records=req.records,
        )
        return self.analyze_in_memory(
            spec=spec,
            records=records,
            project_slug=project.slug,
            workflow_run_id=str(resolved_wf_id) if resolved_wf_id else None,
            dataset_artifact_id=str(resolved_art_id) if resolved_art_id else None,
            near_duplicate_enabled=req.near_duplicate_enabled,
            near_duplicate_threshold=req.near_duplicate_threshold,
            semantic_similarity_enabled=req.semantic_similarity_enabled,
            include_spec_diagnostics=True,
            persist=True,
        )

    def _persist_report_to_storage(
        self,
        *,
        project_id: uuid.UUID,
        project_slug: str,
        report: DatasetIntelligenceReport,
        workflow_run_id: uuid.UUID | None,
    ) -> None:
        storage = self._require_storage()
        payload_bytes = report.model_dump_json(indent=2).encode("utf-8")
        if workflow_run_id is not None:
            rel_path = (
                f"{workflow_artifact_prefix(str(workflow_run_id))}/"
                f"04_intelligence/intelligence_report_v{report.report_version}.json"
            )
            meta = storage.save_file(project_slug, rel_path, payload_bytes, overwrite=True)
            if self._db is not None:
                self._db.add(
                    DatasetArtifact(
                        project_id=project_id,
                        workflow_run_id=workflow_run_id,
                        artifact_type=ArtifactType.INTELLIGENCE,
                        artifact_format="json",
                        relative_path=rel_path,
                        filename=f"intelligence_report_v{report.report_version}.json",
                        mime_type="application/json",
                        file_size=meta.size_bytes,
                        sha256_checksum=meta.sha256,
                        record_count=report.record_count,
                        summary_metadata={
                            "report_id": report.report_id,
                            "report_version": report.report_version,
                            "modality": report.modality,
                            "deterministic_fingerprint": report.deterministic_fingerprint,
                        },
                        version=report.report_version,
                    )
                )
                self._db.commit()
        else:
            rel_path = f"04_intelligence/report_v{report.report_version}.json"
            storage.save_file(project_slug, rel_path, payload_bytes, overwrite=True)

    def list_reports(self, *, project_id: uuid.UUID) -> list[DatasetIntelligenceReport]:
        """List all persisted intelligence reports for a project (newest first)."""
        db = self._require_db()
        storage = self._require_storage()
        project = db.get(Project, project_id)
        if project is None:
            raise IntelligenceNotFoundError(f"Project {project_id} not found.")

        reports_by_id: dict[str, DatasetIntelligenceReport] = {}
        try:
            stored_files = storage.list_files(project.slug)
        except Exception:
            stored_files = []

        for fmeta in stored_files:
            if "04_intelligence/" in fmeta.relative_path and fmeta.relative_path.endswith(".json"):
                try:
                    raw = storage.read_file(project.slug, fmeta.relative_path)
                    rep = DatasetIntelligenceReport.model_validate_json(raw.decode("utf-8"))
                    if rep.project_id == str(project.id):
                        reports_by_id[rep.report_id] = rep
                except Exception:
                    continue

        return sorted(
            reports_by_id.values(),
            key=lambda r: (r.report_version, r.generated_at),
            reverse=True,
        )

    def get_report(self, *, project_id: uuid.UUID, report_id: str) -> DatasetIntelligenceReport:
        for rep in self.list_reports(project_id=project_id):
            if rep.report_id == report_id:
                return rep
        raise IntelligenceNotFoundError(
            f"Intelligence report {report_id} not found in project {project_id}."
        )

    async def regenerate_deficient_records(
        self,
        *,
        project_id: uuid.UUID,
        req: TargetedRegenerationRequest,
    ) -> RegenerationOutcome:
        """Run bounded targeted regeneration while preserving existing accepted records."""
        project, spec = self._get_project_and_spec(project_id, req.specification_id)
        resolve_modality(spec.dataset_type, spec.schema_definition)
        existing_records, resolved_wf_id, _ = self._load_records(
            project=project,
            workflow_run_id=req.workflow_run_id,
            dataset_artifact_id=req.dataset_artifact_id,
            inline_records=None,
        )

        router = self._model_router or get_model_router(self._settings)
        ctx = AgentExecutionContext(
            model_router=router,
            prompt_registry=PromptRegistry(self._settings.resolved_prompts_dir),
            schema_registry=SchemaRegistry(self._settings.resolved_schemas_dir),
            storage_service=self._storage,
        )

        db = self._require_db()
        storage = self._require_storage()
        final_records, outcome = await self._regenerator.regenerate(
            spec=spec,
            existing_records=existing_records,
            request=req,
            context=ctx,
        )

        if outcome.newly_accepted_count > 0:
            jsonl_bytes = (
                "\n".join(json.dumps(r, ensure_ascii=False) for r in final_records) + "\n"
            ).encode("utf-8")
            if resolved_wf_id is not None:
                existing_arts = db.scalars(
                    select(DatasetArtifact).where(
                        DatasetArtifact.project_id == project.id,
                        DatasetArtifact.workflow_run_id == resolved_wf_id,
                        DatasetArtifact.artifact_type == ArtifactType.GENERATION,
                    )
                ).all()
                next_ver = max((a.version for a in existing_arts), default=0) + 1
                rel_path = (
                    f"{workflow_artifact_prefix(str(resolved_wf_id))}/"
                    f"02_generation/targeted_regen_v{next_ver}.jsonl"
                )
                meta = storage.save_file(project.slug, rel_path, jsonl_bytes, overwrite=True)
                art = DatasetArtifact(
                    project_id=project.id,
                    workflow_run_id=resolved_wf_id,
                    artifact_type=ArtifactType.GENERATION,
                    artifact_format="jsonl",
                    relative_path=rel_path,
                    filename=f"targeted_regen_v{next_ver}.jsonl",
                    mime_type="application/x-ndjson",
                    file_size=meta.size_bytes,
                    sha256_checksum=meta.sha256,
                    record_count=len(final_records),
                    summary_metadata={
                        "regeneration_id": outcome.regeneration_id,
                        "reason": outcome.reason,
                        "existing_preserved": outcome.existing_accepted_preserved,
                        "newly_accepted": outcome.newly_accepted_count,
                    },
                    version=next_ver,
                )
                db.add(art)
                db.commit()
                db.refresh(art)
                outcome.output_artifact_id = str(art.id)
                outcome.output_artifact_version = next_ver
            else:
                rel_path = f"04_intelligence/targeted_regen_{outcome.regeneration_id[:8]}.jsonl"
                storage.save_file(project.slug, rel_path, jsonl_bytes, overwrite=True)

        return outcome
