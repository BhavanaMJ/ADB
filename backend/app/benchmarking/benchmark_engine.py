"""Orchestrated deterministic benchmarking engine and report persistence."""

import json
from datetime import datetime, timezone
from typing import Any

from app.benchmarking.metrics import QualityMetricsCalculator
from app.benchmarking.models import BenchmarkReport, SplitConfig, SplitResult
from app.benchmarking.profiler import DatasetProfiler
from app.benchmarking.split_generator import LeakageDetector, SplitGenerator
from app.registries import DatasetSchemaDefinition
from app.storage import StorageService, workflow_artifact_prefix


class BenchmarkEngine:
    """Runs profiling, quality metrics, optional splits, leakage checks, and reporting."""

    ENGINE_VERSION = "3.0.0"

    def __init__(
        self,
        *,
        profiler: DatasetProfiler | None = None,
        metrics_calculator: QualityMetricsCalculator | None = None,
        split_generator: SplitGenerator | None = None,
        leakage_detector: LeakageDetector | None = None,
    ) -> None:
        self._profiler = profiler or DatasetProfiler()
        self._metrics = metrics_calculator or QualityMetricsCalculator()
        self._splitter = split_generator or SplitGenerator()
        self._leakage = leakage_detector or LeakageDetector()

    def run(
        self,
        *,
        records: list[dict[str, Any]],
        dataset_name: str,
        dataset_type: str,
        schema_id: str,
        schema_version: str = "v1",
        schema: DatasetSchemaDefinition | None = None,
        valid_record_count: int | None = None,
        workflow_id: str = "standalone",
        project_id: str = "standalone",
        split_config: SplitConfig | None = None,
    ) -> tuple[BenchmarkReport, SplitResult]:
        """Execute full deterministic benchmark suite and return report + split data."""
        cfg = split_config or SplitConfig()
        split_result = self._splitter.generate(records, cfg)
        leakage_findings = self._leakage.detect(split_result.splits)

        profile = self._profiler.profile(
            records,
            schema=schema,
            valid_record_count=valid_record_count,
            split_counts=split_result.split_counts,
        )
        quality_metrics, unsupported_metrics = self._metrics.compute_quality_metrics(
            records,
            profile,
            schema=schema,
        )
        type_metrics = self._metrics.compute_dataset_type_metrics(dataset_type, records)

        report = BenchmarkReport(
            workflow_id=workflow_id,
            project_id=project_id,
            dataset_name=dataset_name,
            dataset_type=dataset_type,
            schema_id=schema_id,
            schema_version=schema_version,
            executed_at=datetime.now(timezone.utc).isoformat(),
            engine_version=self.ENGINE_VERSION,
            profile=profile,
            quality_metrics=quality_metrics,
            dataset_type_metrics=type_metrics,
            unsupported_metrics=unsupported_metrics,
            split_config=cfg,
            split_summary={
                "enabled": split_result.enabled,
                "random_seed": split_result.random_seed,
                "stratification_requested": split_result.stratification_requested,
                "stratified_applied": split_result.stratified_applied,
                "split_counts": split_result.split_counts,
                "limitations": split_result.limitations,
            },
            leakage_findings=leakage_findings,
            leakage_limitations=list(LeakageDetector.LIMITATIONS),
        )
        return report, split_result

    @staticmethod
    def render_markdown(report: BenchmarkReport) -> str:
        """Render deterministic Markdown benchmark report."""
        p = report.profile
        lines = [
            f"# Benchmark Report: {report.dataset_name}",
            "",
            f"- **Workflow ID:** `{report.workflow_id}`",
            f"- **Project ID:** `{report.project_id}`",
            f"- **Dataset Type:** `{report.dataset_type}`",
            f"- **Schema:** `{report.schema_id}` ({report.schema_version})",
            f"- **Executed At:** {report.executed_at}",
            f"- **Engine Version:** `{report.engine_version}`",
            "",
            "## Dataset Profile",
            "",
            f"- **Total Records:** {p.total_records}",
            f"- **Unique Records:** {p.unique_records}",
            f"- **Duplicate Records:** {p.duplicate_records}",
            f"- **Dataset Size (bytes):** {p.dataset_size_bytes}",
            f"- **Schema Validity:** {p.schema_validity_percentage:.2f}%",
            "",
            "## Quality Metrics",
            "",
            "| Metric | Value | Unit | Formula | Interpretation |",
            "| --- | --- | --- | --- | --- |",
        ]
        for m in report.quality_metrics:
            val_str = f"{m.value}" if m.value is not None else "N/A"
            lines.append(
                f"| `{m.name}` | {val_str} | {m.unit} | `{m.formula}` | {m.interpretation} |"
            )

        lines.extend(["", "## Unsupported Metrics", ""])
        if not report.unsupported_metrics:
            lines.append("None.")
        else:
            for um in report.unsupported_metrics:
                prereqs = ", ".join(um.missing_prerequisites)
                lines.append(
                    f"- **`{um.name}`** (`{um.status}`): {um.interpretation} "
                    f"(Missing prerequisites: {prereqs})"
                )

        lines.extend(["", "## Split & Leakage Summary", ""])
        lines.append(f"- **Splits Enabled:** {report.split_config.enabled}")
        lines.append(f"- **Seed:** {report.split_config.random_seed}")
        lines.append(f"- **Split Counts:** {json.dumps(report.profile.split_counts)}")
        if report.leakage_findings:
            for lf in report.leakage_findings:
                lines.append(f"- **{lf.leakage_type}** ({lf.severity}): {lf.description}")
        else:
            lines.append("- No cross-split leakage detected.")
        lines.append("")
        return "\n".join(lines)

    @classmethod
    def persist_report(
        cls,
        storage: StorageService,
        project_slug: str,
        report: BenchmarkReport,
    ) -> dict[str, str]:
        """Persist profile JSON, benchmark JSON, and benchmark Markdown idempotently."""
        prefix = workflow_artifact_prefix(report.workflow_id)
        profile_rel = f"{prefix}05_benchmark/dataset_profile.json"
        report_rel = f"{prefix}05_benchmark/benchmark_report.json"
        md_rel = f"{prefix}05_benchmark/benchmark_report.md"

        storage.save_file(
            project_slug,
            profile_rel,
            json.dumps(report.profile.model_dump(mode="json"), indent=2, ensure_ascii=False),
            overwrite=True,
        )
        storage.save_file(
            project_slug,
            report_rel,
            json.dumps(report.model_dump(mode="json"), indent=2, ensure_ascii=False),
            overwrite=True,
        )
        storage.save_file(
            project_slug,
            md_rel,
            cls.render_markdown(report),
            overwrite=True,
        )
        return {
            "dataset_profile": profile_rel,
            "benchmark_json": report_rel,
            "benchmark_markdown": md_rel,
        }

