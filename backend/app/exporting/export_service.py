"""Coordinated, immutable, concurrency-safe, workflow-scoped dataset export service."""

import hashlib
import json
import shutil
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from app.exporting._immutable import (
    remove_workspace_file,
    save_immutable_bytes,
    try_create_exclusive,
)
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


def _export_spec_digest(
    *,
    records: list[dict[str, Any]],
    schema: DatasetSchemaDefinition,
    dataset_name: str,
    dataset_type: str,
    dataset_version: int,
    description: str,
    formats: list[ExportFormat],
    splits: dict[str, list[dict[str, Any]]] | None,
    validation_summary: dict[str, Any] | None,
    deduplication_summary: dict[str, Any] | None,
    benchmark_summary: dict[str, Any] | None,
    split_summary: dict[str, Any] | None,
    provenance_summary: dict[str, Any] | None,
    configured_sources: list[str] | None,
    exporter_version: str,
) -> str:
    """Compute canonical SHA-256 digest over all deterministic export specification inputs."""
    canonical_splits = (
        {k: splits[k] for k in sorted(splits.keys())} if splits is not None else None
    )
    payload = {
        "exporter_version": exporter_version,
        "dataset_name": dataset_name,
        "dataset_type": dataset_type,
        "dataset_version": dataset_version,
        "description": description,
        "schema": schema.model_dump(mode="json"),
        "formats": sorted(f.value for f in formats),
        "records": records,
        "splits": canonical_splits,
        "validation_summary": validation_summary,
        "deduplication_summary": deduplication_summary,
        "benchmark_summary": benchmark_summary,
        "split_summary": split_summary,
        "provenance_summary": provenance_summary,
        "configured_sources": list(configured_sources or []),
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class ExportService:
    """Generates immutable, versioned, concurrency-safe, workflow-scoped exports."""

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

    @staticmethod
    def _read_manifest_if_exists(
        storage: StorageService, project_slug: str, manifest_rel: str
    ) -> ExportManifest | None:
        try:
            raw = storage.read_file(project_slug, manifest_rel)
            return ExportManifest.model_validate_json(raw.decode("utf-8"))
        except FileNotFoundStorageError:
            return None

    @staticmethod
    def _cleanup_incomplete_version_dir(
        storage: StorageService, project_slug: str, version_dir: str
    ) -> None:
        """Remove an incomplete version directory only if no export_manifest.json exists."""
        manifest_rel = f"{version_dir}/export_manifest.json"
        try:
            storage.read_file(project_slug, manifest_rel)
            return  # Completed export exists; never delete it.
        except FileNotFoundStorageError:
            pass
        backend = getattr(storage, "_backend", None)
        if isinstance(backend, LocalStorage):
            try:
                target = backend.path_manager.resolve_safe_path(project_slug, version_dir)
                if target.is_dir():
                    shutil.rmtree(target, ignore_errors=True)
            except Exception:
                pass

    def _reserve_target_version(
        self,
        *,
        storage: StorageService,
        project_slug: str,
        packaging_root: str,
        requested_version: int | None,
        content_digest: str,
        reservation_ttl_seconds: float = 30.0,
        wait_timeout_seconds: float = 5.0,
    ) -> tuple[int, ExportManifest | None, str | None]:
        """Atomically reserve an export version or return an existing identical manifest."""
        owner = str(uuid.uuid4())
        version = requested_version if requested_version is not None else 1

        while True:
            version_dir = f"{packaging_root}/v{version}"
            manifest_rel = f"{version_dir}/export_manifest.json"
            existing = self._read_manifest_if_exists(storage, project_slug, manifest_rel)
            if existing is not None:
                if existing.encoding_metadata.get("content_digest") == content_digest:
                    return version, existing, None
                if requested_version is not None:
                    raise ExportConflictError(
                        f"Immutable export v{requested_version} already exists with "
                        "different specification."
                    )
                version += 1
                continue

            res_rel = f"{packaging_root}/.v{version}.reservation"
            now = datetime.now(timezone.utc)
            res_payload = json.dumps(
                {
                    "owner": owner,
                    "content_digest": content_digest,
                    "created_at": now.isoformat(),
                    "expires_at": (
                        now + timedelta(seconds=reservation_ttl_seconds)
                    ).isoformat(),
                }
            ).encode("utf-8")

            if try_create_exclusive(
                storage=storage,
                project_slug=project_slug,
                relative_path=res_rel,
                data=res_payload,
            ):
                # Re-check manifest in case another worker completed right before our lock
                existing_after = self._read_manifest_if_exists(
                    storage, project_slug, manifest_rel
                )
                if existing_after is not None:
                    remove_workspace_file(
                        storage=storage, project_slug=project_slug, relative_path=res_rel
                    )
                    if existing_after.encoding_metadata.get("content_digest") == content_digest:
                        return version, existing_after, None
                    if requested_version is not None:
                        raise ExportConflictError(
                            f"Immutable export v{requested_version} already exists with "
                            "different specification."
                        )
                    version += 1
                    continue
                return version, None, res_rel

            # Reservation file exists: inspect whether active or abandoned
            try:
                res_raw = storage.read_file(project_slug, res_rel).decode("utf-8")
                res_data = json.loads(res_raw)
                res_digest = res_data.get("content_digest")
                expires_at = datetime.fromisoformat(str(res_data["expires_at"]))
                is_expired = expires_at <= datetime.now(timezone.utc)
            except FileNotFoundStorageError:
                continue
            except Exception:
                is_expired = False
                res_digest = None

            if is_expired:
                # Recover abandoned reservation ONLY if not completed
                self._cleanup_incomplete_version_dir(storage, project_slug, version_dir)
                remove_workspace_file(
                    storage=storage, project_slug=project_slug, relative_path=res_rel
                )
                continue

            if res_digest == content_digest:
                # Identical concurrent request: wait for the active owner to finish
                deadline = time.monotonic() + wait_timeout_seconds
                while time.monotonic() < deadline:
                    done_manifest = self._read_manifest_if_exists(
                        storage, project_slug, manifest_rel
                    )
                    if done_manifest is not None:
                        return version, done_manifest, None
                    try:
                        storage.read_file(project_slug, res_rel)
                    except FileNotFoundStorageError:
                        break
                    time.sleep(0.02)
                # Active owner failed or released reservation; retry loop
                continue

            # Different content digest is actively reserving this version
            if requested_version is not None:
                raise ExportConflictError(
                    f"Immutable export v{requested_version} is reserved by a conflicting export."
                )
            version += 1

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
        reservation_ttl_seconds: float = 30.0,
        wait_timeout_seconds: float = 5.0,
        after_reserve_hook: Callable[[int], None] | None = None,
    ) -> ExportResult:
        """Export requested formats immutably with atomic version reservation and rollback."""
        requested_formats = formats or [
            ExportFormat.JSONL,
            ExportFormat.PARQUET,
            ExportFormat.HUGGINGFACE,
        ]
        prefix = workflow_artifact_prefix(workflow_id)
        packaging_root = f"{prefix}07_packaging"
        content_digest = _export_spec_digest(
            records=records,
            schema=schema,
            dataset_name=dataset_name,
            dataset_type=dataset_type,
            dataset_version=dataset_version,
            description=description,
            formats=requested_formats,
            splits=splits,
            validation_summary=validation_summary,
            deduplication_summary=deduplication_summary,
            benchmark_summary=benchmark_summary,
            split_summary=split_summary,
            provenance_summary=provenance_summary,
            configured_sources=configured_sources,
            exporter_version=self.EXPORTER_VERSION,
        )

        target_version, existing_manifest, reservation_rel = self._reserve_target_version(
            storage=storage,
            project_slug=project_slug,
            packaging_root=packaging_root,
            requested_version=export_version,
            content_digest=content_digest,
            reservation_ttl_seconds=reservation_ttl_seconds,
            wait_timeout_seconds=wait_timeout_seconds,
        )
        version_dir = f"{packaging_root}/v{target_version}"

        if existing_manifest is not None:
            pkg_rel = self._review.scoped_path(
                workflow_id, self._review.PACKAGE_NAME, export_version=target_version
            )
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

        if after_reserve_hook is not None:
            after_reserve_hook(target_version)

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
                    "parquet_numeric_policy": (
                        "integer uses lossless int64; number uses lossless IEEE 754 float64 "
                        "(rejecting precision loss and keeping bool distinct from int/number)."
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
                    export_version=target_version,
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
        finally:
            if reservation_rel is not None:
                remove_workspace_file(
                    storage=storage,
                    project_slug=project_slug,
                    relative_path=reservation_rel,
                )

    @staticmethod
    def _cleanup_partial_files(
        storage: StorageService,
        project_slug: str,
        rel_paths: list[str],
    ) -> None:
        """Delete ONLY files newly created during the failed operation."""
        for rel in reversed(rel_paths):
            remove_workspace_file(
                storage=storage, project_slug=project_slug, relative_path=rel
            )
