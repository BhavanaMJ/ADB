"""Coordinated, immutable, concurrency-safe, workflow-scoped dataset export service."""

import contextlib
import hashlib
import json
import logging
import shutil
import threading
import time
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from typing import Any

from app.exporting._immutable import (
    atomic_version_lock,
    remove_workspace_file,
    save_immutable_bytes,
    write_bytes_atomic,
)
from app.exporting.csv_exporter import CsvExporter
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

logger = logging.getLogger(__name__)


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


class _ReservationRenewer:
    """Background lease renewer keeping an active export reservation from expiring."""

    def __init__(
        self,
        *,
        storage: StorageService,
        project_slug: str,
        res_rel: str,
        lock_rel: str,
        owner_token: str,
        ttl_seconds: float,
    ) -> None:
        self._storage = storage
        self._project_slug = project_slug
        self._res_rel = res_rel
        self._lock_rel = lock_rel
        self._owner = owner_token
        self._ttl = ttl_seconds
        self._interval = max(0.02, ttl_seconds / 3.0)
        self._stop = threading.Event()
        self._stop_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._failure: ExportEngineError | None = None
        self._started = False
        self._shutdown_acknowledged = False
        self._thread = threading.Thread(target=self._loop, daemon=True)

    def start(self) -> None:
        with self._state_lock:
            self._started = True
        self._thread.start()

    def stop(self, timeout_seconds: float = 5.0) -> None:
        """Stop the renewer, guarantee termination, and propagate any recorded failure.

        Raises `ExportEngineError` if the thread remains alive after `timeout_seconds`
        so callers defer cleanup/release instead of racing with a live renewer.
        If the thread has terminated and a renewal failure or ownership loss was
        recorded, propagates that original typed exception without acknowledging a
        clean shutdown.
        """
        with self._stop_lock:
            self._stop.set()
            if self._thread.is_alive():
                self._thread.join(timeout=timeout_seconds)
            if self._thread.is_alive():
                raise ExportEngineError(
                    f"Reservation lease renewer for {self._res_rel!r} did not terminate "
                    f"within {timeout_seconds:.1f}s; deferring cleanup and reservation release "
                    "to prevent concurrent reservation access."
                )
            with self._state_lock:
                if self._failure is not None:
                    raise self._failure
                self._shutdown_acknowledged = True

    def _record_failure(self, exc: ExportEngineError) -> None:
        with self._state_lock:
            if self._failure is None:
                self._failure = exc

    def check_health(self) -> None:
        """Raise ExportEngineError if lease renewal failed, lost ownership, or died."""
        with self._state_lock:
            if self._failure is not None:
                raise self._failure
            if self._started and not self._stop.is_set() and not self._thread.is_alive():
                raise ExportEngineError(
                    f"Reservation lease renewal thread stopped unexpectedly for {self._res_rel!r}."
                )

    def _is_stopping(self) -> bool:
        if self._stop.is_set():
            return True
        with self._state_lock:
            return self._shutdown_acknowledged

    def _loop(self) -> None:
        while not self._stop.wait(self._interval):
            if self._is_stopping():
                return
            try:
                with atomic_version_lock(
                    storage=self._storage,
                    project_slug=self._project_slug,
                    lock_rel_path=self._lock_rel,
                ):
                    if self._is_stopping():
                        return
                    raw = self._storage.read_file(self._project_slug, self._res_rel).decode(
                        "utf-8"
                    )
                    data = json.loads(raw)
                    if data.get("owner") != self._owner:
                        self._record_failure(
                            ExportConflictError(
                                f"Reservation ownership lost for {self._res_rel!r}: "
                                f"expected {self._owner!r}, found {data.get('owner')!r}."
                            )
                        )
                        return
                    now = datetime.now(timezone.utc)
                    data["expires_at"] = (now + timedelta(seconds=self._ttl)).isoformat()
                    data["heartbeat_at"] = now.isoformat()
                    if self._is_stopping():
                        return
                    write_bytes_atomic(
                        storage=self._storage,
                        project_slug=self._project_slug,
                        relative_path=self._res_rel,
                        data=json.dumps(data).encode("utf-8"),
                    )
            except Exception as exc:
                if self._stop.is_set():
                    return
                wrapped = (
                    exc
                    if isinstance(exc, ExportEngineError)
                    else ExportEngineError(
                        f"Reservation lease renewal failed for {self._res_rel!r}: {exc}"
                    )
                )
                self._record_failure(wrapped)
                return


class ExportService:
    """Generates immutable, versioned, concurrency-safe, workflow-scoped exports."""

    EXPORTER_VERSION = "3.0.0"

    def __init__(
        self,
        *,
        jsonl_exporter: JsonlExporter | None = None,
        parquet_exporter: ParquetExporter | None = None,
        csv_exporter: CsvExporter | None = None,
        hf_exporter: HuggingFaceExporter | None = None,
        card_generator: DatasetCardGenerator | None = None,
        review_generator: ReviewPackageGenerator | None = None,
    ) -> None:
        self._jsonl = jsonl_exporter or JsonlExporter()
        self._parquet = parquet_exporter or ParquetExporter()
        self._csv = csv_exporter or CsvExporter()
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
            return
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
    ) -> tuple[int, ExportManifest | None, str | None, str | None, str]:
        """Atomically reserve an export version or return an existing identical manifest."""
        if not isinstance(getattr(storage, "_backend", None), LocalStorage):
            raise ExportEngineError(
                "Concurrency-safe export reservation requires LocalStorage atomic primitives."
            )

        owner = str(uuid.uuid4())
        version = requested_version if requested_version is not None else 1

        while True:
            version_dir = f"{packaging_root}/v{version}"
            manifest_rel = f"{version_dir}/export_manifest.json"
            res_rel = f"{packaging_root}/.v{version}.reservation"
            lock_rel = f"{packaging_root}/.v{version}.lease.lock"

            action: str = "retry"
            existing_manifest: ExportManifest | None = None
            active_digest: str | None = None

            with atomic_version_lock(
                storage=storage, project_slug=project_slug, lock_rel_path=lock_rel
            ):
                existing = self._read_manifest_if_exists(storage, project_slug, manifest_rel)
                if existing is not None:
                    if existing.encoding_metadata.get("content_digest") == content_digest:
                        return version, existing, None, lock_rel, owner
                    if requested_version is not None:
                        raise ExportConflictError(
                            f"Immutable export v{requested_version} already exists with "
                            "different specification."
                        )
                    action = "advance"
                else:
                    res_data: dict[str, Any] | None = None
                    try:
                        res_raw = storage.read_file(project_slug, res_rel).decode("utf-8")
                        res_data = json.loads(res_raw)
                    except FileNotFoundStorageError:
                        res_data = None
                    except Exception:
                        res_data = {"owner": "corrupt", "expires_at": "1970-01-01T00:00:00+00:00"}

                    is_expired = False
                    if res_data is not None:
                        try:
                            expires_at = datetime.fromisoformat(str(res_data["expires_at"]))
                            is_expired = expires_at <= datetime.now(timezone.utc)
                        except Exception:
                            is_expired = True

                    if res_data is None or is_expired:
                        if is_expired:
                            # Atomic ownership transition: only the lock holder cleans & takes over
                            self._cleanup_incomplete_version_dir(
                                storage, project_slug, version_dir
                            )
                        now = datetime.now(timezone.utc)
                        new_res = {
                            "owner": owner,
                            "content_digest": content_digest,
                            "created_at": now.isoformat(),
                            "expires_at": (
                                now + timedelta(seconds=reservation_ttl_seconds)
                            ).isoformat(),
                        }
                        write_bytes_atomic(
                            storage=storage,
                            project_slug=project_slug,
                            relative_path=res_rel,
                            data=json.dumps(new_res).encode("utf-8"),
                        )
                        return version, None, res_rel, lock_rel, owner

                    active_digest = res_data.get("content_digest")
                    if active_digest == content_digest:
                        action = "wait"
                    elif requested_version is not None:
                        raise ExportConflictError(
                            f"Immutable export v{requested_version} is actively reserved by a "
                            "conflicting export."
                        )
                    else:
                        action = "advance"

            if action == "advance":
                version += 1
                continue

            if action == "wait":
                deadline = time.monotonic() + wait_timeout_seconds
                while time.monotonic() < deadline:
                    existing_manifest = self._read_manifest_if_exists(
                        storage, project_slug, manifest_rel
                    )
                    if existing_manifest is not None:
                        return version, existing_manifest, None, lock_rel, owner
                    try:
                        storage.read_file(project_slug, res_rel)
                    except FileNotFoundStorageError:
                        break
                    time.sleep(0.02)

    def _handle_existing_export(
        self,
        *,
        storage: StorageService,
        project_slug: str,
        workflow_id: str,
        target_version: int,
        existing_manifest: ExportManifest,
        schema: DatasetSchemaDefinition,
        records: list[dict[str, Any]],
        dataset_name: str,
        dataset_type: str,
        dataset_version: int,
        description: str,
        validation_summary: dict[str, Any] | None,
        deduplication_summary: dict[str, Any] | None,
        benchmark_summary: dict[str, Any] | None,
        split_summary: dict[str, Any] | None,
        configured_sources: list[str] | None,
        include_review_package: bool,
        require_mandatory_reports_for_review: bool,
        max_review_package_size_bytes: int,
    ) -> ExportResult:
        """Return existing export idempotently, generating/verifying review ZIP if requested."""
        version_dir = f"{workflow_artifact_prefix(workflow_id)}07_packaging/v{target_version}"
        manifest_rel = f"{version_dir}/export_manifest.json"
        pkg_rel = self._review.scoped_path(
            workflow_id, self._review.PACKAGE_NAME, export_version=target_version
        )

        review_pkg_path: str | None = None
        review_pkg_checksum: str | None = None

        try:
            storage.read_file(project_slug, pkg_rel)
            pkg_exists = True
        except FileNotFoundStorageError:
            pkg_exists = False

        if pkg_exists:
            verified_path, verified_sha = self._review.verify_existing_package(
                storage=storage,
                project_slug=project_slug,
                workflow_id=workflow_id,
                export_version=target_version,
                records=records,
            )
            review_pkg_path = verified_path
            review_pkg_checksum = verified_sha
        elif include_review_package:
            try:
                card_markdown = storage.read_file(
                    project_slug, existing_manifest.dataset_card_ref
                ).decode("utf-8")
            except FileNotFoundStorageError:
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

            pkg_created_paths: list[str] = []
            try:
                pkg_manifest = self._review.generate(
                    storage=storage,
                    project_slug=project_slug,
                    workflow_id=workflow_id,
                    dataset_name=dataset_name,
                    schema=schema,
                    records=records,
                    dataset_card_markdown=card_markdown,
                    export_manifest_payload=existing_manifest.model_dump(mode="json"),
                    workflow_metadata={
                        "project_id": existing_manifest.project_id,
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
                    created_paths=pkg_created_paths,
                )
                review_pkg_path = pkg_manifest.package_path
                review_pkg_checksum = pkg_manifest.package_sha256
            except Exception:
                for rel in reversed(pkg_created_paths):
                    remove_workspace_file(
                        storage=storage, project_slug=project_slug, relative_path=rel
                    )
                raise

        return ExportResult(
            export_version=target_version,
            manifest_path=manifest_rel,
            dataset_card_path=existing_manifest.dataset_card_ref,
            review_package_path=review_pkg_path,
            review_package_checksum=review_pkg_checksum,
            files=existing_manifest.files,
            commercial_ready=False,
            release_ready=False,
            manifest=existing_manifest,
        )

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
        before_cleanup_hook: Callable[[], None] | None = None,
    ) -> ExportResult:
        """Export requested formats immutably with lease renewal and owner-verified cleanup."""
        requested_formats = formats or [
            ExportFormat.JSONL,
            ExportFormat.PARQUET,
            ExportFormat.CSV,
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

        target_version, existing_manifest, reservation_rel, lock_rel, owner_token = (
            self._reserve_target_version(
                storage=storage,
                project_slug=project_slug,
                packaging_root=packaging_root,
                requested_version=export_version,
                content_digest=content_digest,
                reservation_ttl_seconds=reservation_ttl_seconds,
                wait_timeout_seconds=wait_timeout_seconds,
            )
        )
        version_dir = f"{packaging_root}/v{target_version}"

        if existing_manifest is not None:
            return self._handle_existing_export(
                storage=storage,
                project_slug=project_slug,
                workflow_id=workflow_id,
                target_version=target_version,
                existing_manifest=existing_manifest,
                schema=schema,
                records=records,
                dataset_name=dataset_name,
                dataset_type=dataset_type,
                dataset_version=dataset_version,
                description=description,
                validation_summary=validation_summary,
                deduplication_summary=deduplication_summary,
                benchmark_summary=benchmark_summary,
                split_summary=split_summary,
                configured_sources=configured_sources,
                include_review_package=include_review_package,
                require_mandatory_reports_for_review=require_mandatory_reports_for_review,
                max_review_package_size_bytes=max_review_package_size_bytes,
            )

        assert reservation_rel is not None
        assert lock_rel is not None
        renewer = _ReservationRenewer(
            storage=storage,
            project_slug=project_slug,
            res_rel=reservation_rel,
            lock_rel=lock_rel,
            owner_token=owner_token,
            ttl_seconds=reservation_ttl_seconds,
        )
        renewer.start()

        exported_files: list[ExportedFileInfo] = []
        created_paths: list[str] = []
        primary_exc: BaseException | None = None

        try:
            if after_reserve_hook is not None:
                after_reserve_hook(target_version)

            self._verify_lease_health_and_ownership(
                renewer=renewer,
                storage=storage,
                project_slug=project_slug,
                res_rel=reservation_rel,
                lock_rel=lock_rel,
                owner_token=owner_token,
            )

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
                provenance_summary=provenance_summary,
            )
            card_rel = self._cards.persist(
                storage,
                project_slug,
                card_markdown,
                relative_path=f"{version_dir}/README.md",
                created_paths=created_paths,
            )

            if ExportFormat.JSONL in requested_formats:
                self._verify_lease_health_and_ownership(
                    renewer=renewer,
                    storage=storage,
                    project_slug=project_slug,
                    res_rel=reservation_rel,
                    lock_rel=lock_rel,
                    owner_token=owner_token,
                )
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
                self._verify_lease_health_and_ownership(
                    renewer=renewer,
                    storage=storage,
                    project_slug=project_slug,
                    res_rel=reservation_rel,
                    lock_rel=lock_rel,
                    owner_token=owner_token,
                )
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

            if ExportFormat.CSV in requested_formats:
                self._verify_lease_health_and_ownership(
                    renewer=renewer,
                    storage=storage,
                    project_slug=project_slug,
                    res_rel=reservation_rel,
                    lock_rel=lock_rel,
                    owner_token=owner_token,
                )
                csv_files = self._csv.export_with_splits(
                    storage=storage,
                    project_slug=project_slug,
                    full_records=records,
                    schema=schema,
                    splits=splits,
                    base_dir=f"{version_dir}/csv",
                    created_paths=created_paths,
                )
                exported_files.extend(csv_files)

            if ExportFormat.HUGGINGFACE in requested_formats:
                self._verify_lease_health_and_ownership(
                    renewer=renewer,
                    storage=storage,
                    project_slug=project_slug,
                    res_rel=reservation_rel,
                    lock_rel=lock_rel,
                    owner_token=owner_token,
                )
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
                    "csv_encoding": "utf-8",
                    "csv_formula_injection_protected": ExportFormat.CSV in requested_formats,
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

            self._verify_lease_health_and_ownership(
                renewer=renewer,
                storage=storage,
                project_slug=project_slug,
                res_rel=reservation_rel,
                lock_rel=lock_rel,
                owner_token=owner_token,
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
                self._verify_lease_health_and_ownership(
                    renewer=renewer,
                    storage=storage,
                    project_slug=project_slug,
                    res_rel=reservation_rel,
                    lock_rel=lock_rel,
                    owner_token=owner_token,
                )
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

            self._verify_lease_health_and_ownership(
                renewer=renewer,
                storage=storage,
                project_slug=project_slug,
                res_rel=reservation_rel,
                lock_rel=lock_rel,
                owner_token=owner_token,
            )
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
        except BaseException as exc:
            primary_exc = exc
            raise
        finally:
            try:
                renewer.stop()
            except ExportEngineError as stop_exc:
                if renewer._thread.is_alive():
                    # Renewer is still alive: never run cleanup/release concurrently.
                    logger.error(
                        "Renewer failed to terminate for %s; deferring cleanup/release: %s",
                        reservation_rel,
                        stop_exc,
                    )
                else:
                    # Renewer has terminated, but recorded a failure/ownership loss.
                    if before_cleanup_hook is not None:
                        before_cleanup_hook()
                    self._cleanup_and_release_if_owned(
                        storage=storage,
                        project_slug=project_slug,
                        res_rel=reservation_rel,
                        lock_rel=lock_rel,
                        owner_token=owner_token,
                        created_paths=created_paths,
                    )
                if primary_exc is None:
                    raise stop_exc
                with contextlib.suppress(Exception):
                    primary_exc.__renewer_stop_error__ = stop_exc  # type: ignore[attr-defined]
            else:
                if primary_exc is not None:
                    if before_cleanup_hook is not None:
                        before_cleanup_hook()
                    self._cleanup_and_release_if_owned(
                        storage=storage,
                        project_slug=project_slug,
                        res_rel=reservation_rel,
                        lock_rel=lock_rel,
                        owner_token=owner_token,
                        created_paths=created_paths,
                    )
                else:
                    self._release_if_owned(
                        storage=storage,
                        project_slug=project_slug,
                        res_rel=reservation_rel,
                        lock_rel=lock_rel,
                        owner_token=owner_token,
                    )

    @classmethod
    def _verify_lease_health_and_ownership(
        cls,
        *,
        renewer: _ReservationRenewer,
        storage: StorageService,
        project_slug: str,
        res_rel: str,
        lock_rel: str,
        owner_token: str,
    ) -> None:
        """Fail closed if lease renewal failed, renewer died, or ownership was lost."""
        renewer.check_health()
        with atomic_version_lock(
            storage=storage, project_slug=project_slug, lock_rel_path=lock_rel
        ):
            if not cls._is_reservation_owner(storage, project_slug, res_rel, owner_token):
                raise ExportConflictError(
                    f"Export reservation {res_rel!r} is no longer owned by {owner_token!r}."
                )
        renewer.check_health()

    @staticmethod
    def _is_reservation_owner(
        storage: StorageService, project_slug: str, res_rel: str, owner_token: str
    ) -> bool:
        try:
            raw = storage.read_file(project_slug, res_rel).decode("utf-8")
            data = json.loads(raw)
            return bool(data.get("owner") == owner_token)
        except Exception:
            return False

    @classmethod
    def _cleanup_and_release_if_owned(
        cls,
        *,
        storage: StorageService,
        project_slug: str,
        res_rel: str,
        lock_rel: str,
        owner_token: str,
        created_paths: list[str],
    ) -> None:
        """Delete created_paths and reservation ONLY if owner_token still owns the reservation."""
        try:
            with atomic_version_lock(
                storage=storage, project_slug=project_slug, lock_rel_path=lock_rel
            ):
                if not cls._is_reservation_owner(storage, project_slug, res_rel, owner_token):
                    return
                for rel in reversed(created_paths):
                    remove_workspace_file(
                        storage=storage, project_slug=project_slug, relative_path=rel
                    )
                remove_workspace_file(
                    storage=storage, project_slug=project_slug, relative_path=res_rel
                )
        except Exception:
            return

    @classmethod
    def _release_if_owned(
        cls,
        *,
        storage: StorageService,
        project_slug: str,
        res_rel: str,
        lock_rel: str,
        owner_token: str,
    ) -> None:
        """Release reservation file ONLY if owner_token still owns it."""
        try:
            with atomic_version_lock(
                storage=storage, project_slug=project_slug, lock_rel_path=lock_rel
            ):
                if cls._is_reservation_owner(storage, project_slug, res_rel, owner_token):
                    remove_workspace_file(
                        storage=storage, project_slug=project_slug, relative_path=res_rel
                    )
        except Exception:
            return
