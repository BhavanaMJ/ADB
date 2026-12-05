"""Deterministic dataset card generator (07_packaging/README.md)."""

import json
from collections import Counter
from datetime import datetime, timezone
from typing import Any

from app.exporting._immutable import save_immutable_bytes
from app.registries import DatasetSchemaDefinition
from app.storage import StorageService


class DatasetCardGenerator:
    """Generates accurate, non-fabricated dataset cards from verified metadata."""

    def render(
        self,
        *,
        dataset_name: str,
        description: str,
        dataset_type: str,
        dataset_version: int,
        schema: DatasetSchemaDefinition,
        records: list[dict[str, Any]],
        validation_summary: dict[str, Any] | None = None,
        deduplication_summary: dict[str, Any] | None = None,
        benchmark_summary: dict[str, Any] | None = None,
        split_summary: dict[str, Any] | None = None,
        configured_sources: list[str] | None = None,
        provenance_summary: dict[str, Any] | None = None,
        license_info: str | None = None,
        citation_info: str | None = None,
        maintainer_info: str | None = None,
    ) -> str:
        """Render a deterministic Markdown dataset card with all 23 required sections."""
        created_at = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        origin_counts = Counter(str(r.get("origin") or "unknown") for r in records)
        total = len(records)

        sources = [s.strip() for s in (configured_sources or []) if s.strip()]
        sources_text = ", ".join(sources) if sources else "Not provided"
        license_text = (
            license_info.strip()
            if isinstance(license_info, str) and license_info.strip()
            else "Unverified / Not provided (commercial_ready=false)"
        )
        citation_text = (
            citation_info.strip()
            if isinstance(citation_info, str) and citation_info.strip()
            else "Not provided"
        )
        maintainer_text = (
            maintainer_info.strip()
            if isinstance(maintainer_info, str) and maintainer_info.strip()
            else "Not provided"
        )

        val_text = (
            json.dumps(validation_summary, indent=2, ensure_ascii=False)
            if validation_summary
            else "Not provided"
        )
        dedup_text = (
            json.dumps(deduplication_summary, indent=2, ensure_ascii=False)
            if deduplication_summary
            else "Not provided"
        )
        bench_text = (
            json.dumps(benchmark_summary, indent=2, ensure_ascii=False)
            if benchmark_summary
            else "Not provided"
        )
        split_text = (
            json.dumps(split_summary, indent=2, ensure_ascii=False)
            if split_summary
            else "Not used (unsplit dataset)"
        )

        schema_rows = "\n".join(
            f"| `{f.name}` | `{f.field_type}` | {str(f.required).lower()} | {f.description} |"
            for f in schema.fields
        )

        synthetic_count = origin_counts.get("synthetic", 0)
        sourced_count = origin_counts.get("sourced", 0)
        transformed_count = origin_counts.get("transformed", 0)
        unknown_count = origin_counts.get("unknown", 0)

        lines = [
            f"# {dataset_name}",
            "",
            "## 1. Dataset Title",
            dataset_name,
            "",
            "## 2. Short Description",
            description or "Not provided",
            "",
            "## 3. Dataset Purpose",
            (
                f"Local-first `{dataset_type}` dataset produced by ADB "
                "(Autonomous Dataset Builder) for evaluation, experimentation, and structured QA."
            ),
            "",
            "## 4. Intended Use",
            (
                "Research, local evaluation, and schema-compliant experimentation. "
                "Requires independent review and license verification before production release."
            ),
            "",
            "## 5. Out-of-Scope and Inappropriate Uses",
            (
                "Not cleared for commercial redistribution or high-stakes decisions without "
                "explicit legal/licensing review. Synthetic records must not be treated as "
                "verified factual ground truth."
            ),
            "",
            "## 6. Dataset Structure",
            f"- **Dataset Type:** `{dataset_type}`",
            f"- **Schema ID:** `{schema.schema_id}` (`{schema.version}`)",
            "",
            "## 7. Schema and Fields",
            "| Field | Type | Required | Description |",
            "| --- | --- | --- | --- |",
            schema_rows,
            "",
            "## 8. Record Count",
            f"{total} record(s)",
            "",
            "## 9. Dataset Version",
            f"v{dataset_version}",
            "",
            "## 10. Dataset Creation Date",
            created_at,
            "",
            "## 11. Generation Methodology",
            (
                "Generated and curated via the ADB multi-agent LangGraph pipeline "
                "(planner, researcher, synthesizer, curator, validator, reviewer, "
                "benchmarker, exporter)."
            ),
            "",
            "## 12. Synthetic / Sourced / Transformed Breakdown",
            f"- **synthetic:** {synthetic_count}",
            f"- **sourced:** {sourced_count}",
            f"- **transformed:** {transformed_count}",
            f"- **unknown:** {unknown_count}",
            "",
            "## 13. Data Collection Sources",
            sources_text,
            "",
            "## 14. Provenance Information",
            (
                "Each record retains its `origin` classification (`synthetic`, `sourced`, or "
                "`transformed`) and any attached source/attribution metadata. "
                "Synthetic records are not factual ground truth."
            ),
            *(
                [
                    "",
                    "```json",
                    json.dumps(provenance_summary, indent=2, ensure_ascii=False),
                    "```",
                ]
                if provenance_summary
                else []
            ),
            "",
            "## 15. License Information",
            license_text,
            "",
            "## 16. Known Limitations",
            (
                "Automated structural validation and deterministic quality metrics (schema, "
                "taxonomy labels, duplicates, and Unicode script counts) do not prove factual "
                "accuracy, semantic quality, transliterated-language validity, native-speaker "
                "accuracy, legal clearance, or absence of semantic bias. Human review is required."
            ),
            "",
            "## 17. Bias and Quality Considerations",
            (
                "Inspect category/label distributions, duplicate rates, and source provenance "
                "before downstream training or evaluation."
            ),
            "",
            "## 18. Validation Results",
            "```json",
            val_text,
            "```",
            "",
            "## 19. Deduplication Summary",
            "```json",
            dedup_text,
            "```",
            "",
            "## 20. Benchmark Summary",
            "```json",
            bench_text,
            "```",
            "",
            "## 21. Split Configuration",
            "```json",
            split_text,
            "```",
            "",
            "## 22. Citation Information",
            citation_text,
            "",
            "## 23. Contact / Maintainer Information",
            maintainer_text,
            "",
        ]
        return "\n".join(lines)

    def persist(
        self,
        storage: StorageService,
        project_slug: str,
        content: str,
        relative_path: str = "07_packaging/README.md",
        created_paths: list[str] | None = None,
    ) -> str:
        """Persist dataset card immutably to the project workspace."""
        save_immutable_bytes(
            storage=storage,
            project_slug=project_slug,
            relative_path=relative_path,
            data=content.encode("utf-8"),
            created_paths=created_paths,
        )
        return relative_path
