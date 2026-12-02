"""Coordinated, immutable, workflow-scoped dataset export service."""

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from app.exporting._immutable import save_immutable_bytes
from app.exporting.dataset_card_generator import DatasetCardGenerator
from app.exporting.exceptions import ExportConflictError, ExportEngineError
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
from app.storage import LocalStorage, StorageService, workflow_artifact_prefix
from app.storage.exceptions import FileNotFoundStorageError


def _records_digest(records: list[dict[str, Any]], formats: list[ExportFormat]) -> str:
    payload = {
        "formats": sorted(f.value for f in formats),
        "records": records,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ExportService:
    """Generates immutable, versioned, workflow-scoped exports with safe rollback."""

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

    def _resolve_target_version(
        self,
        *,
        storage: StorageService,
        project_slug: str,
        packaging_root: str,
        requested_version: int | None,
        content_digest: str,
    ) -> tuple[int, ExportManifest | None]:
        """Return (target_version, existing_identical_manifest_or_None)."""
        if requested_version is not None:
            manifest_rel = f"{packaging_root}/v{requested_version}/export_manifest.json"
            try:
                raw = storage.read_file(project_slug, manifest_rel)
                existing = ExportManifest.model_validate_json(raw.decode("utf-8"))
                existing_digest = existing.encoding_metadata.get("content_digest")
                if existing_digest == content_digest:
                    return requested_version, existing
                raise ExportConflictError(
                    f"Immutable export v{requested_version} already exists with different content."
                )
            except FileNotFoundStorageError:
                return requested_version, None

        # Auto-version: find existing v1, v2, ...
        version = 1
        while True:
            manifest_rel = f"{packaging_root}/v{version}/export_manifest.json"
            try:
                raw = storage.read_file(project_slug, manifest_rel)
                existing = ExportManifest.model_validate_json(raw.decode("utf-8"))
                if existing.encoding_metadata.get("content_digest") == content_digest:
                    return version, existing
                version += 1
            except FileNotFoundStorageError:
                return version, None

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
        export_version: int | None = None,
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
        require_mandatory_reports_for_review: bool = True,
        max_export_size_bytes: int = 100 * 1024 * 1024,
        max_review_package_size_bytes: int = 100 * 1024 * 1024,
    ) -> ExportResult:
        """Export requested formats immutably, verify integrity, and rollback only new files."""
        requested_formats = formats or [
            ExportFormat.JSONL,
            ExportFormat.PARQUET,
            ExportFormat.HUGGINGFACE,
        ]
        prefix = workflow_artifact_prefix(workflow_id)
        packaging_root = f"{prefix}07_packaging"
        content_digest = _records_digest(records, requested_formats)

        target_version, existing_manifest = self._resolve_target_version(
            storage=storage,
            project_slug=project_slug,
            packaging_root=packaging_root,
            requested_version=export_version,
            content_digest=content_digest,
        )
        version_dir = f"{packaging_root}/v{target_version}"

        if existing_manifest is not None:
            pkg_rel = self._review.scoped_path(workflow_id, self._review.PACKAGE_NAME)
            pkg_checksum: str | None = None
            try:
                pkg_bytes = storage.read_file(project_slug, pkg_rel)
                pkg_checksum = hashlib.sha256(pkg_bytes).hexdigest()
            except FileNotFoundStorageError:
                pkg_rel = None  # type: ignore[assignment]
            return ExportResult(
                export_version=target_version,
                manifest_path=f"{version_dir}/export_manifest.json",
                dataset_card_path=existing_manifest.dataset_card_ref,
                review_package_path=pkg_rel if pkg_checksum else None,
                review_package_checksum=pkg_checksum,
                files=existing_manifest.files,
                commercial_ready=False,
                release_ready=False,
                manifest=existing_manifest,
            )

        exported_files: list[ExportedFileInfo] = []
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
            card_rel = self._cards.persist(
                storage,
                project_slug,
                card_markdown,
                relative_path=f"{version_dir}/README.md",
                created_paths=created_paths,
            )

            if ExportFormat.JSONL in requested_formats:
                jsonl_files = self._jsonl.export_with_splits(
                    storage=storage,
                    project_slug=project_slug,
                    full_records=records,
                    splits=splits,
                    base_dir=f"{version_dir}/jsonl",
                    created_paths=created_paths,
                )
                exported_files.extend(jsonl_files)

            if ExportFormat.PARQUET in requested_formats:
                parquet_files = self._parquet.export_with_splits(
                    storage=storage,
                    project_slug=project_slug,
                    full_records=records,
                    schema=schema,
                    splits=splits,
                    base_dir=f"{version_dir}/parquet",
                    created_paths=created_paths,
                )
                exported_files.extend(parquet_files)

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
                    base_dir=f"{version_dir}/huggingface",
                    created_paths=created_paths,
                )
                exported_files.extend(hf_files)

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
                export_version=target_version,
                schema_id=schema.schema_id,
                schema_version=schema.version,
                export_timestamp=datetime.now(timezone.utc).isoformat(),
                export_formats=[fmt.value for fmt in requested_formats],
                files=exported_files,
                record_counts={"full": len(records), **split_counts},
                split_counts=split_counts,
                encoding_metadata={
                    "content_digest": content_digest,
                    "parquet_nested_encoding": (
                        "Native Arrow list/struct for typed nested schemas; canonical JSON "
                        "string with adb_json_fields Arrow schema metadata for arbitrary objects."
                    ),
                },
                validation_report_ref=f"{prefix}04_quality/validation_report.json",
                benchmark_report_ref=f"{prefix}05_benchmark/benchmark_report.json",
                dataset_card_ref=card_rel,
                provenance_summary=provenance_summary or {},
                exporter_version=self.EXPORTER_VERSION,
                commercial_ready=False,
                release_ready=False,
            )

            manifest_rel = f"{version_dir}/export_manifest.json"
            manifest_bytes = json.dumps(
                manifest.model_dump(mode="json"), indent=2, ensure_ascii=False
            ).encode("utf-8")
            save_immutable_bytes(
                storage=storage,
                project_slug=project_slug,
                relative_path=manifest_rel,
                data=manifest_bytes,
                created_paths=created_paths,
            )

            if ExportFormat.HUGGINGFACE in requested_formats:
                save_immutable_bytes(
                    storage=storage,
                    project_slug=project_slug,
                    relative_path=f"{version_dir}/huggingface/export_manifest.json",
                    data=manifest_bytes,
                    created_paths=created_paths,
                )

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
                        "export_version": target_version,
                        "schema_id": schema.schema_id,
                        "schema_version": schema.version,
                        "record_count": len(records),
                    },
                    export_manifest_path=manifest_rel,
                    require_mandatory_reports=require_mandatory_reports_for_review,
                    max_size_bytes=max_review_package_size_bytes,
                    created_paths=created_paths,
                )
                review_pkg_path = pkg_manifest.package_path
                review_pkg_checksum = pkg_manifest.package_sha256

            return ExportResult(
                export_version=target_version,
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
        """Delete ONLY files newly created during the failed operation."""
        backend = getattr(storage, "_backend", None)
        if not isinstance(backend, LocalStorage):
            return
        for rel in reversed(rel_paths):
            try:
                p = backend.path_manager.resolve_safe_path(project_slug, rel)
                if p.is_file():
                    p.unlink(missing_ok=True)
            except Exception:
                continue
