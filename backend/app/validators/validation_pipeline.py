"""Orchestrated deterministic validation pipeline and report persistence."""

import json
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from app.registries import SchemaRegistry
from app.storage import StorageService, workflow_artifact_prefix
from app.validators.models import (
    ExtraFieldPolicy,
    FindingSeverity,
    ValidationFinding,
    ValidationReport,
    ValidationStatus,
)
from app.validators.quality_validator import QualityValidator
from app.validators.schema_validator import SchemaValidator


class ValidationPipeline:
    """Combines schema validation, quality checks, and report generation."""

    ENGINE_VERSION = "3.0.0"

    def __init__(
        self,
        *,
        schema_validator: SchemaValidator | None = None,
        quality_validator: QualityValidator | None = None,
    ) -> None:
        self._schema_validator = schema_validator or SchemaValidator()
        self._quality_validator = quality_validator or QualityValidator()

    def validate(
        self,
        *,
        schema_registry: SchemaRegistry,
        schema_id: str,
        schema_version: str = "v1",
        records: list[Any],
        workflow_id: str = "standalone",
        project_id: str = "standalone",
        dataset_name: str = "dataset",
        extra_field_policy: ExtraFieldPolicy = ExtraFieldPolicy.PRESERVE_INFO,
        taxonomy: dict[str, Any] | None = None,
    ) -> ValidationReport:
        """Execute schema and quality validation and return a ValidationReport."""
        schema = schema_registry.load_schema(schema_id, version=schema_version)

        schema_findings, invalid_indices = self._schema_validator.validate(
            schema,
            records,
            extra_field_policy=extra_field_policy,
            taxonomy=taxonomy,
        )
        dict_records = [r for r in records if isinstance(r, dict)]
        quality_findings, provenance_summary = self._quality_validator.validate(
            schema,
            dict_records,
        )

        all_findings: list[ValidationFinding] = schema_findings + quality_findings
        severity_counts = Counter(f.severity.value for f in all_findings)
        error_count = severity_counts.get(FindingSeverity.ERROR.value, 0)
        warning_count = severity_counts.get(FindingSeverity.WARNING.value, 0)
        info_count = severity_counts.get(FindingSeverity.INFO.value, 0)

        duplicate_ids = [
            f.record_id
            for f in schema_findings
            if f.rule_id == "SCHEMA_DUPLICATE_RECORD_ID" and f.record_id is not None
        ]

        total_records = len(records)
        invalid_records = len(invalid_indices)
        valid_records = max(0, total_records - invalid_records)

        has_blocking = any(f.blocking for f in all_findings)
        if total_records == 0 or has_blocking:
            status = ValidationStatus.BLOCKED if has_blocking else ValidationStatus.FAILED
            passed = False
        elif error_count > 0:
            status = ValidationStatus.FAILED
            passed = False
        elif warning_count > 0:
            status = ValidationStatus.PASSED_WITH_WARNINGS
            passed = True
        else:
            status = ValidationStatus.PASSED
            passed = True

        rules_executed = list(SchemaValidator.RULES_EXECUTED) + list(
            QualityValidator.RULES_EXECUTED
        )

        return ValidationReport(
            workflow_id=workflow_id,
            project_id=project_id,
            dataset_name=dataset_name,
            schema_id=schema.schema_id,
            schema_version=schema.version,
            validation_timestamp=datetime.now(timezone.utc).isoformat(),
            total_records=total_records,
            valid_records=valid_records,
            invalid_records=invalid_records,
            warning_count=warning_count,
            error_count=error_count,
            info_count=info_count,
            duplicate_record_ids=duplicate_ids,
            passed=passed,
            status=status,
            rules_executed=rules_executed,
            findings=all_findings,
            summary_by_severity={
                "error": error_count,
                "warning": warning_count,
                "info": info_count,
            },
            provenance_summary=provenance_summary,
            validation_engine_version=self.ENGINE_VERSION,
        )

    @staticmethod
    def render_markdown(report: ValidationReport) -> str:
        """Render deterministic Markdown validation report."""
        lines = [
            f"# Validation Report: {report.dataset_name}",
            "",
            f"- **Workflow ID:** `{report.workflow_id}`",
            f"- **Project ID:** `{report.project_id}`",
            f"- **Schema:** `{report.schema_id}` ({report.schema_version})",
            f"- **Status:** `{report.status.value}` (passed={str(report.passed).lower()})",
            f"- **Validation Timestamp:** {report.validation_timestamp}",
            f"- **Engine Version:** `{report.validation_engine_version}`",
            "",
            "## Summary Counts",
            "",
            f"- **Total Records:** {report.total_records}",
            f"- **Valid Records:** {report.valid_records}",
            f"- **Invalid Records:** {report.invalid_records}",
            f"- **Errors:** {report.error_count}",
            f"- **Warnings:** {report.warning_count}",
            f"- **Info:** {report.info_count}",
            "",
            "## Findings",
            "",
        ]
        if not report.findings:
            lines.append("No validation findings recorded.")
        else:
            lines.append("| Severity | Rule | Record ID | Field | Blocking | Message |")
            lines.append("| --- | --- | --- | --- | --- | --- |")
            for f in report.findings[:200]:
                rec = f.record_id or "-"
                fld = f.field or "-"
                msg = f.message.replace("|", "\\|")
                lines.append(
                    f"| {f.severity.value} | `{f.rule_id}` | `{rec}` | `{fld}` "
                    f"| {str(f.blocking).lower()} | {msg} |"
                )
            if len(report.findings) > 200:
                lines.append("")
                lines.append(f"_Truncated {len(report.findings) - 200} additional findings._")
        lines.append("")
        return "\n".join(lines)

    @classmethod
    def persist_report(
        cls,
        storage: StorageService,
        project_slug: str,
        report: ValidationReport,
    ) -> dict[str, str]:
        """Persist JSON and Markdown validation reports idempotently."""
        prefix = workflow_artifact_prefix(report.workflow_id)
        json_rel = f"{prefix}04_quality/validation_report.json"
        md_rel = f"{prefix}04_quality/validation_report.md"
        storage.save_file(
            project_slug,
            json_rel,
            json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False),
            overwrite=True,
        )
        storage.save_file(
            project_slug,
            md_rel,
            cls.render_markdown(report),
            overwrite=True,
        )
        return {"validation_json": json_rel, "validation_markdown": md_rel}

