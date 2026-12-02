"""Coordinated dataset export service with atomic verification and rollback."""

import json
from datetime import datetime, timezone
from typing import Any

from app.exporting.dataset_card_generator import DatasetCardGenerator
from app.exporting.exceptions import ExportEngineError
from app.exporting.huggingface_exporter import HuggingFaceExporter
from app.exporting.jsonl_exporter import JsonlExporter
from app.exporting.models import (
    ExportedFileInfo,
    ExportFormat,
    ExportManifest,
    ExportResult,
)
from app.exporting.parquet_exporter import ParquetExporter
from app.exporting.review_package_generator import ReviewPackageGenerator
from app.registries import DatasetSchemaDefinition
from app.storage import LocalStorage, StorageService


class ExportService:
    """Generates verified JSONL, Parquet, Hugging Face, Dataset Card, and Review ZIPs."""

    EXPORTER_VERSION = "3.0.0"

    def __init__(
        self,
        *,
        jsonl_exporter: JsonlExporter | None = None,
        parquet_exporter: ParquetExporter | None = None,
        hf_exporter: HuggingFaceExporter | None = None,
        card_generator: DatasetCardGenerator | None = None,
        review_generator: ReviewPackageGenerator | None = None,
    ) -> None:
        self._jsonl = jsonl_exporter or JsonlExporter()
        self._parquet = parquet_exporter or ParquetExporter()
        self._hf = hf_exporter or HuggingFaceExporter(jsonl_exporter=self._jsonl)
        self._cards = card_generator or DatasetCardGenerator()
        self._review = review_generator or ReviewPackageGenerator()

    def export_dataset(
        self,
        *,
        storage: StorageService,
        project_id: str,
        project_slug: str,
        workflow_id: str,
        dataset_name: str,
        dataset_type: str,
        dataset_version: int = 1,
        description: str = "",
        schema: DatasetSchemaDefinition,
        records: list[dict[str, Any]],
        formats: list[ExportFormat] | None = None,
        splits: dict[str, list[dict[str, Any]]] | None = None,
        validation_summary: dict[str, Any] | None = None,
        deduplication_summary: dict[str, Any] | None = None,
        benchmark_summary: dict[str, Any] | None = None,
        split_summary: dict[str, Any] | None = None,
        provenance_summary: dict[str, Any] | None = None,
        configured_sources: list[str] | None = None,
        include_review_package: bool = True,
        max_export_size_bytes: int = 100 * 1024 * 1024,
        max_review_package_size_bytes: int = 100 * 1024 * 1024,
    ) -> ExportResult:
        """Export requested formats, verify integrity, and generate manifest & review package."""
        requested_formats = formats or [
            ExportFormat.JSONL,
            ExportFormat.PARQUET,
            ExportFormat.HUGGINGFACE,
        ]
        exported_files: list[ExportedFileInfo] = []

        # Track newly created files for cleanup on partial failure
        created_paths: list[str] = []
        try:
            card_markdown = self._cards.render(
                dataset_name=dataset_name,
                description=description,
                dataset_type=dataset_type,
                dataset_version=dataset_version,
                schema=schema,
                records=records,
                validation_summary=validation_summary,
                deduplication_summary=deduplication_summary,
                benchmark_summary=benchmark_summary,
                split_summary=split_summary,
                configured_sources=configured_sources,
            )
            card_rel = self._cards.persist(storage, project_slug, card_markdown)
            created_paths.append(card_rel)

            if ExportFormat.JSONL in requested_formats:
                jsonl_files = self._jsonl.export_with_splits(
                    storage=storage,
                    project_slug=project_slug,
                    full_records=records,
                    splits=splits,
                )
                exported_files.extend(jsonl_files)
                created_paths.extend(f.relative_path for f in jsonl_files)

            if ExportFormat.PARQUET in requested_formats:
                parquet_files = self._parquet.export_with_splits(
                    storage=storage,
                    project_slug=project_slug,
                    full_records=records,
                    schema=schema,
                    splits=splits,
                )
                exported_files.extend(parquet_files)
                created_paths.extend(f.relative_path for f in parquet_files)

            if ExportFormat.HUGGINGFACE in requested_formats:
                hf_files = self._hf.export_directory(
                    storage=storage,
                    project_slug=project_slug,
                    dataset_name=dataset_name,
                    dataset_version=dataset_version,
                    schema=schema,
                    records=records,
                    dataset_card_markdown=card_markdown,
                    provenance_summary=provenance_summary or {},
                    splits=splits,
                )
                exported_files.extend(hf_files)
                created_paths.extend(f.relative_path for f in hf_files)

            total_bytes = sum(f.file_size for f in exported_files)
            if total_bytes > max_export_size_bytes:
                raise ExportEngineError(
                    f"Total export size {total_bytes} exceeds max limit {max_export_size_bytes}"
                )

            split_counts = (
                {k: len(v) for k, v in splits.items()}
                if splits
                else {"full": len(records)}
            )
            manifest = ExportManifest(
                project_id=project_id,
                workflow_id=workflow_id,
                dataset_name=dataset_name,
                dataset_version=dataset_version,
                schema_id=schema.schema_id,
                schema_version=schema.version,
                export_timestamp=datetime.now(timezone.utc).isoformat(),
                export_formats=[fmt.value for fmt in requested_formats],
                files=exported_files,
                record_counts={"full": len(records), **split_counts},
                split_counts=split_counts,
                validation_report_ref="04_quality/validation_report.json",
                benchmark_report_ref="05_benchmark/benchmark_report.json",
                dataset_card_ref=card_rel,
                provenance_summary=provenance_summary or {},
                exporter_version=self.EXPORTER_VERSION,
                commercial_ready=False,
                release_ready=False,
            )

            manifest_rel = "07_packaging/export_manifest.json"
            manifest_json = json.dumps(
                manifest.model_dump(mode="json"), indent=2, ensure_ascii=False
            )
            storage.save_file(project_slug, manifest_rel, manifest_json, overwrite=True)
            created_paths.append(manifest_rel)

            # Also mirror export_manifest.json inside huggingface directory if requested
            if ExportFormat.HUGGINGFACE in requested_formats:
                hf_manifest_rel = "07_packaging/huggingface/export_manifest.json"
                storage.save_file(project_slug, hf_manifest_rel, manifest_json, overwrite=True)
                created_paths.append(hf_manifest_rel)

            review_pkg_path: str | None = None
            review_pkg_checksum: str | None = None
            if include_review_package:
                pkg_manifest = self._review.generate(
                    storage=storage,
                    project_slug=project_slug,
                    workflow_id=workflow_id,
                    dataset_name=dataset_name,
                    schema=schema,
                    records=records,
                    dataset_card_markdown=card_markdown,
                    export_manifest_payload=manifest.model_dump(mode="json"),
                    workflow_metadata={
                        "project_id": project_id,
                        "workflow_id": workflow_id,
                        "dataset_name": dataset_name,
                        "dataset_type": dataset_type,
                        "schema_id": schema.schema_id,
                        "schema_version": schema.version,
                        "record_count": len(records),
                    },
                    max_size_bytes=max_review_package_size_bytes,
                )
                review_pkg_path = pkg_manifest.package_path
                review_pkg_checksum = pkg_manifest.package_sha256

            return ExportResult(
                manifest_path=manifest_rel,
                dataset_card_path=card_rel,
                review_package_path=review_pkg_path,
                review_package_checksum=review_pkg_checksum,
                files=exported_files,
                commercial_ready=False,
                release_ready=False,
                manifest=manifest,
            )
        except Exception:
            self._cleanup_partial_files(storage, project_slug, created_paths)
            raise

    @staticmethod
    def _cleanup_partial_files(
        storage: StorageService,
        project_slug: str,
        rel_paths: list[str],
    ) -> None:
        backend = getattr(storage, "_backend", None)
        if not isinstance(backend, LocalStorage):
            return
        for rel in rel_paths:
            try:
                p = backend.path_manager.resolve_safe_path(project_slug, rel)
                if p.is_file():
                    p.unlink(missing_ok=True)
            except Exception:
                continue
