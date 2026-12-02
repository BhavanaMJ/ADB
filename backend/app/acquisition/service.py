"""Orchestration service for search, preview, selected acquisition, import, and provenance."""

import json
import logging
import uuid
from datetime import datetime, timezone
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy.orm import Session

from app.acquisition.exceptions import (
    AcquisitionError,
    AcquisitionLimitError,
    LocalImportError,
)
from app.acquisition.importer import LocalDatasetImporter
from app.acquisition.license import classify_license_evidence
from app.acquisition.models import (
    AcquisitionRunManifest,
    AcquisitionStatus,
    LicenseEvidenceStatus,
    LocalImportReport,
    ProvenanceRecord,
    SourceItem,
    SourceSearchRequest,
    SourceSearchResult,
)
from app.acquisition.providers.registry import ProviderRegistry, build_provider_registry
from app.acquisition.security import SafeHttpDownloader
from app.core.config import Settings, get_settings
from app.database.models.acquisition import AcquiredSourceItem, AcquisitionRun
from app.database.repositories.acquisition_repository import AcquisitionRepository
from app.database.repositories.project_repository import ProjectRepository
from app.storage import FileNotFoundStorageError, StorageService

logger = logging.getLogger(__name__)


def _rollback_created_files(
    storage: StorageService, project_slug: str, created_paths: list[str]
) -> list[str]:
    """Delete only files created by the current failed operation; return failed cleanup paths."""
    failures: list[str] = []
    backend = getattr(storage, "_backend", None)
    if backend is None:
        return list(created_paths)
    for rel in reversed(created_paths):
        try:
            backend.delete_file(project_slug, rel)
        except FileNotFoundStorageError:
            continue
        except Exception as exc:
            logger.error(
                "Compensating cleanup failed for %s/%s: %s", project_slug, rel, exc
            )
            failures.append(rel)
    return failures


def _safe_extension_from_item(item: SourceItem, mime_type: str | None) -> str:
    if item.original_media_url:
        path = item.original_media_url.split("?", 1)[0]
        ext = PurePosixPath(path).suffix.lower()
        if ext and len(ext) <= 8 and ext.isalnum() is False and ext.startswith("."):
            return ext
    if mime_type:
        if "jpeg" in mime_type or "jpg" in mime_type:
            return ".jpg"
        if "png" in mime_type:
            return ".png"
        if "webp" in mime_type:
            return ".webp"
        if "svg" in mime_type:
            return ".svg"
        if "mpeg" in mime_type or "mp3" in mime_type:
            return ".mp3"
        if "ogg" in mime_type:
            return ".ogg"
    return ".bin"


class AcquisitionService:
    """Coordinates search, selection, secure download, local import, and provenance manifests."""

    def __init__(
        self,
        *,
        db: Session,
        storage: StorageService,
        settings: Settings | None = None,
        registry: ProviderRegistry | None = None,
        downloader: SafeHttpDownloader | None = None,
        importer: LocalDatasetImporter | None = None,
    ) -> None:
        self._db = db
        self._storage = storage
        self._settings = settings or get_settings()
        self._projects = ProjectRepository(db)
        self._repo = AcquisitionRepository(db)
        self._registry = registry or build_provider_registry(self._settings)
        self._downloader = downloader or SafeHttpDownloader(
            connect_timeout=self._settings.acquisition_connect_timeout,
            read_timeout=self._settings.acquisition_read_timeout,
            total_timeout=self._settings.acquisition_total_timeout,
            max_redirects=self._settings.acquisition_max_redirects,
            max_bytes=self._settings.acquisition_max_item_bytes,
            user_agent=self._settings.wikimedia_user_agent,
        )
        self._importer = importer or LocalDatasetImporter(
            max_bytes=self._settings.acquisition_import_max_bytes,
            max_rows=self._settings.acquisition_import_max_rows,
        )

    def _require_project(self, project_id: uuid.UUID) -> tuple[uuid.UUID, str]:
        project = self._projects.get_by_id(project_id)
        if project is None:
            raise AcquisitionError(f"Project {project_id} not found.")
        return project.id, project.slug

    def list_providers(self) -> list[Any]:
        return self._registry.list_descriptors()

    def search_sources(
        self,
        *,
        project_id: uuid.UUID,
        request: SourceSearchRequest,
    ) -> SourceSearchResult:
        """Search a provider without downloading media, persisting preview session."""
        _, slug = self._require_project(project_id)
        if request.page_size > self._settings.acquisition_max_search_results:
            raise AcquisitionLimitError(
                f"page_size={request.page_size} exceeds limit "
                f"{self._settings.acquisition_max_search_results}."
            )
        provider = self._registry.get(request.provider)
        result = provider.search(request)
        search_id = str(uuid.uuid4())
        result.search_id = search_id
        session_rel = f"01_research/acquisitions/searches/{search_id}.json"
        self._storage.save_file(
            slug,
            session_rel,
            json.dumps(result.model_dump(mode="json"), indent=2, ensure_ascii=False),
            overwrite=False,
        )
        return result

    def get_search_session(
        self, *, project_id: uuid.UUID, search_id: str
    ) -> SourceSearchResult:
        """Load a previously persisted discovery search session."""
        _, slug = self._require_project(project_id)
        # Validate UUID shape to prevent path traversal in search_id.
        try:
            clean_id = str(uuid.UUID(search_id))
        except ValueError as exc:
            raise AcquisitionError(f"Invalid search_id {search_id!r}.") from exc
        session_rel = f"01_research/acquisitions/searches/{clean_id}.json"
        try:
            raw = self._storage.read_file(slug, session_rel).decode("utf-8")
        except FileNotFoundStorageError as exc:
            raise AcquisitionError(f"Search session {search_id!r} not found.") from exc
        return SourceSearchResult.model_validate(json.loads(raw))

    def acquire_selected(
        self,
        *,
        project_id: uuid.UUID,
        provider_id: str,
        search_id: str,
        selected_provider_item_ids: list[str],
        allowed_media_types: set[str] | None = None,
    ) -> AcquisitionRun:
        """Acquire ONLY server-persisted selected items from a verified search session."""
        _, slug = self._require_project(project_id)
        provider = self._registry.get(provider_id)

        if not selected_provider_item_ids:
            raise AcquisitionLimitError("At least one item must be explicitly selected.")

        seen_ids: set[str] = set()
        for raw_pid in selected_provider_item_ids:
            pid = raw_pid.strip()
            if not pid:
                raise AcquisitionError("Selected provider_item_id cannot be empty.")
            if pid in seen_ids:
                raise AcquisitionLimitError(
                    f"Duplicate selected provider_item_id {pid!r} is not permitted."
                )
            seen_ids.add(pid)

        session = self.get_search_session(project_id=project_id, search_id=search_id)
        if session.provider.lower() != provider.provider_id.lower():
            raise AcquisitionError(
                f"Provider mismatch: search session {search_id!r} belongs to "
                f"{session.provider!r}, not {provider.provider_id!r}."
            )

        by_id = {item.provider_item_id: item for item in session.items}
        missing_ids = [
            pid.strip() for pid in selected_provider_item_ids if pid.strip() not in by_id
        ]
        if missing_ids:
            raise AcquisitionError(
                f"Unknown selected provider_item_id(s) for search {search_id!r}: {missing_ids}."
            )

        items_to_acquire = [by_id[pid.strip()] for pid in selected_provider_item_ids]
        if len(items_to_acquire) > self._settings.acquisition_max_selected_items:
            raise AcquisitionLimitError(
                f"Selected item count ({len(items_to_acquire)}) exceeds max limit "
                f"({self._settings.acquisition_max_selected_items})."
            )

        started_at = datetime.now(timezone.utc)
        run = AcquisitionRun(
            project_id=project_id,
            provider=provider.provider_id,
            search_query=f"selected:{len(items_to_acquire)}",
            filter_summary={"search_id": search_id} if search_id else {},
            status=AcquisitionStatus.ACQUIRING.value,
            selected_count=len(items_to_acquire),
            acquired_count=0,
            failed_count=0,
            rejected_count=0,
            started_at=started_at,
            error_summary=[],
        )
        self._repo.create_run(run)

        allowed_hosts = provider.allowed_download_hosts()
        run_dir = f"01_research/acquisitions/{run.id}"
        run_created_paths: list[str] = []
        provenance_records: list[ProvenanceRecord] = []
        errors: list[str] = []
        total_bytes = 0

        for item in items_to_acquire:
            if allowed_media_types and item.media_type not in allowed_media_types:
                run.rejected_count += 1
                msg = (
                    f"Rejected {item.provider_item_id}: "
                    f"disallowed media_type {item.media_type!r}."
                )
                errors.append(msg)
                self._repo.add_item(
                    AcquiredSourceItem(
                        project_id=project_id,
                        acquisition_run_id=run.id,
                        provider=provider.provider_id,
                        provider_item_id=item.provider_item_id,
                        title=item.title,
                        creator=item.creator,
                        source_page_url=item.source_page_url,
                        original_media_url=item.original_media_url,
                        media_type=item.media_type,
                        mime_type=item.mime_type,
                        acquisition_status=AcquisitionStatus.REJECTED.value,
                        license_evidence_status=item.license_evidence.license_evidence_status.value,
                        error_message=msg,
                    )
                )
                continue

            # Idempotent / duplicate check by provider_item_id
            existing_dup = self._repo.find_acquired_duplicate(
                project_id=project_id,
                provider=provider.provider_id,
                provider_item_id=item.provider_item_id,
            )
            if existing_dup is not None:
                run.rejected_count += 1
                msg = f"Duplicate skipped: {item.provider_item_id} already acquired."
                errors.append(msg)
                self._repo.add_item(
                    AcquiredSourceItem(
                        project_id=project_id,
                        acquisition_run_id=run.id,
                        provider=provider.provider_id,
                        provider_item_id=item.provider_item_id,
                        title=item.title,
                        creator=item.creator,
                        source_page_url=item.source_page_url,
                        original_media_url=item.original_media_url,
                        media_type=item.media_type,
                        mime_type=item.mime_type,
                        acquisition_status=AcquisitionStatus.REJECTED.value,
                        license_evidence_status=item.license_evidence.license_evidence_status.value,
                        error_message=msg,
                    )
                )
                continue

            if not item.original_media_url:
                run.failed_count += 1
                msg = f"Failed {item.provider_item_id}: missing original_media_url."
                errors.append(msg)
                self._repo.add_item(
                    AcquiredSourceItem(
                        project_id=project_id,
                        acquisition_run_id=run.id,
                        provider=provider.provider_id,
                        provider_item_id=item.provider_item_id,
                        title=item.title,
                        acquisition_status=AcquisitionStatus.FAILED.value,
                        license_evidence_status=item.license_evidence.license_evidence_status.value,
                        error_message=msg,
                    )
                )
                continue

            try:
                dl = self._downloader.download_to_temp(
                    item.original_media_url,
                    allowed_hosts=allowed_hosts,
                )
            except Exception as exc:
                run.failed_count += 1
                msg = f"Failed {item.provider_item_id}: {exc}"
                errors.append(msg)
                self._repo.add_item(
                    AcquiredSourceItem(
                        project_id=project_id,
                        acquisition_run_id=run.id,
                        provider=provider.provider_id,
                        provider_item_id=item.provider_item_id,
                        title=item.title,
                        creator=item.creator,
                        source_page_url=item.source_page_url,
                        original_media_url=item.original_media_url,
                        media_type=item.media_type,
                        mime_type=item.mime_type,
                        acquisition_status=AcquisitionStatus.FAILED.value,
                        license_evidence_status=item.license_evidence.license_evidence_status.value,
                        error_message=str(exc),
                    )
                )
                continue

            try:
                if total_bytes + dl.size_bytes > self._settings.acquisition_max_total_bytes:
                    raise AcquisitionLimitError(
                        f"Total acquisition size exceeds max limit "
                        f"({self._settings.acquisition_max_total_bytes} bytes)."
                    )

                sha_dup = self._repo.find_acquired_duplicate(
                    project_id=project_id,
                    provider=provider.provider_id,
                    file_checksum=dl.sha256,
                )
                if sha_dup is not None:
                    run.rejected_count += 1
                    msg = f"Duplicate checksum skipped for {item.provider_item_id} ({dl.sha256})."
                    errors.append(msg)
                    self._repo.add_item(
                        AcquiredSourceItem(
                            project_id=project_id,
                            acquisition_run_id=run.id,
                            provider=provider.provider_id,
                            provider_item_id=item.provider_item_id,
                            title=item.title,
                            acquisition_status=AcquisitionStatus.REJECTED.value,
                            license_evidence_status=(
                                item.license_evidence.license_evidence_status.value
                            ),
                            error_message=msg,
                        )
                    )
                    continue

                payload_bytes = dl.temp_path.read_bytes()
            except AcquisitionLimitError as exc:
                run.rejected_count += 1
                errors.append(str(exc))
                self._repo.add_item(
                    AcquiredSourceItem(
                        project_id=project_id,
                        acquisition_run_id=run.id,
                        provider=provider.provider_id,
                        provider_item_id=item.provider_item_id,
                        title=item.title,
                        acquisition_status=AcquisitionStatus.REJECTED.value,
                        license_evidence_status=item.license_evidence.license_evidence_status.value,
                        error_message=str(exc),
                    )
                )
                continue
            finally:
                dl.temp_path.unlink(missing_ok=True)

            item_uuid = uuid.uuid4()
            ext = _safe_extension_from_item(item, dl.mime_type)
            asset_rel = f"{run_dir}/items/{item_uuid}{ext}"
            prov_rel = f"{run_dir}/items/{item_uuid}.provenance.json"
            retrieved_at = datetime.now(timezone.utc)
            prov = ProvenanceRecord(
                source_item_id=str(item_uuid),
                provider=provider.provider_id,
                provider_item_id=item.provider_item_id,
                source_page_url=item.source_page_url,
                original_media_url=item.original_media_url,
                retrieved_at=retrieved_at,
                creator=item.creator,
                title=item.title,
                description=item.description,
                reported_license_id=item.license_evidence.reported_license_id,
                reported_license_url=item.license_evidence.reported_license_url,
                attribution_text=item.license_evidence.attribution_text,
                source_metadata=item.source_metadata,
                media_type=item.media_type,
                mime_type=dl.mime_type,
                file_size_bytes=dl.size_bytes,
                sha256=dl.sha256,
                project_id=str(project_id),
                acquisition_run_id=str(run.id),
                relative_storage_path=asset_rel,
                license_evidence_status=item.license_evidence.license_evidence_status,
                classification_summary=item.license_evidence.classification_summary,
                rights_review_required=True,
                commercial_ready=False,
                release_ready=False,
                origin="sourced",
            )
            item_created_paths: list[str] = []
            try:
                self._storage.save_file(slug, asset_rel, payload_bytes, overwrite=False)
                item_created_paths.append(asset_rel)
                self._storage.save_file(
                    slug,
                    prov_rel,
                    json.dumps(prov.model_dump(mode="json"), indent=2, ensure_ascii=False),
                    overwrite=False,
                )
                item_created_paths.append(prov_rel)
            except Exception as exc:
                cleanup_failures = _rollback_created_files(
                    self._storage, slug, item_created_paths
                )
                run.failed_count += 1
                msg = f"Storage failure for {item.provider_item_id}: {exc}"
                errors.append(msg)
                item_err = str(exc)
                if cleanup_failures:
                    for failed_rel in cleanup_failures:
                        logger.error(
                            "Per-item cleanup failed project_id=%s run_id=%s path=%s",
                            project_id,
                            run.id,
                            failed_rel,
                        )
                    cleanup_msg = (
                        f"Cleanup required for {item.provider_item_id}; "
                        f"remaining paths: {', '.join(cleanup_failures)}"
                    )
                    errors.append(cleanup_msg)
                    item_err = f"{item_err} | {cleanup_msg}"
                self._repo.add_item(
                    AcquiredSourceItem(
                        project_id=project_id,
                        acquisition_run_id=run.id,
                        provider=provider.provider_id,
                        provider_item_id=item.provider_item_id,
                        title=item.title,
                        acquisition_status=AcquisitionStatus.FAILED.value,
                        license_evidence_status=item.license_evidence.license_evidence_status.value,
                        error_message=item_err,
                    )
                )
                continue

            run_created_paths.extend(item_created_paths)
            total_bytes += dl.size_bytes
            provenance_records.append(prov)
            run.acquired_count += 1
            self._repo.add_item(
                AcquiredSourceItem(
                    id=item_uuid,
                    project_id=project_id,
                    acquisition_run_id=run.id,
                    provider=provider.provider_id,
                    provider_item_id=item.provider_item_id,
                    title=item.title,
                    creator=item.creator,
                    source_page_url=item.source_page_url,
                    original_media_url=item.original_media_url,
                    media_type=item.media_type,
                    mime_type=dl.mime_type,
                    acquisition_status=AcquisitionStatus.ACQUIRED.value,
                    license_evidence_status=item.license_evidence.license_evidence_status.value,
                    rights_review_required=True,
                    commercial_ready=False,
                    release_ready=False,
                    relative_storage_path=asset_rel,
                    provenance_path=prov_rel,
                    file_checksum=dl.sha256,
                    file_size_bytes=dl.size_bytes,
                    source_metadata=item.source_metadata,
                    provenance_metadata=prov.model_dump(mode="json"),
                )
            )

        completed_at = datetime.now(timezone.utc)
        if run.acquired_count > 0 and run.failed_count == 0 and run.rejected_count == 0:
            run.status = AcquisitionStatus.ACQUIRED.value
        elif run.acquired_count > 0:
            run.status = AcquisitionStatus.NEEDS_REVIEW.value
        else:
            run.status = AcquisitionStatus.FAILED.value
        run.completed_at = completed_at
        run.error_summary = errors

        manifest = AcquisitionRunManifest(
            acquisition_run_id=str(run.id),
            project_id=str(project_id),
            provider=provider.provider_id,
            status=run.status,
            selected_count=run.selected_count,
            acquired_count=run.acquired_count,
            failed_count=run.failed_count,
            rejected_count=run.rejected_count,
            started_at=started_at,
            completed_at=completed_at,
            items=provenance_records,
            errors=errors,
            commercial_ready=False,
            release_ready=False,
        )
        manifest_rel = f"{run_dir}/provenance_manifest.json"
        try:
            manifest_meta = self._storage.save_file(
                slug,
                manifest_rel,
                json.dumps(manifest.model_dump(mode="json"), indent=2, ensure_ascii=False),
                overwrite=False,
            )
            run_created_paths.append(manifest_rel)
            run.manifest_path = manifest_rel
            run.manifest_sha256 = manifest_meta.sha256
            self._db.commit()
            self._db.refresh(run)
            return run
        except Exception as exc:
            self._db.rollback()
            cleanup_failures = _rollback_created_files(
                self._storage, slug, run_created_paths
            )
            if cleanup_failures:
                for failed_rel in cleanup_failures:
                    logger.error(
                        "Run rollback cleanup failed project_id=%s run_id=%s path=%s",
                        project_id,
                        run.id,
                        failed_rel,
                    )
                raise AcquisitionError(
                    f"Acquisition commit/manifest failed ({exc}) and cleanup failed for "
                    f"paths {cleanup_failures}."
                ) from exc
            raise AcquisitionError(
                f"Acquisition failed ({exc}); newly created files were rolled back."
            ) from exc

    def import_local_dataset(
        self,
        *,
        project_id: uuid.UUID,
        filename: str,
        raw_bytes: bytes,
        confirm_overwrite: bool = False,
        parquet_module: Any | None = None,
    ) -> LocalImportReport:
        """Import a local CSV/JSON/JSONL/Parquet file with provenance & duplicate guards."""
        _, slug = self._require_project(project_id)
        parsed = self._importer.parse_bytes(
            filename=filename,
            raw_bytes=raw_bytes,
            parquet_module=parquet_module,
        )

        # Prevent silent duplicate or overwrite without explicit confirmation.
        existing = self._repo.find_acquired_duplicate(
            project_id=project_id,
            provider="local_import",
            provider_item_id=parsed.filename,
        )
        if existing is not None and not confirm_overwrite:
            raise LocalImportError(
                f"Imported dataset {parsed.filename!r} already exists in project; "
                "set confirm_overwrite=true to create a new versioned import record."
            )

        started_at = datetime.now(timezone.utc)
        run = AcquisitionRun(
            project_id=project_id,
            provider="local_import",
            search_query=parsed.filename,
            filter_summary={
                "format": parsed.file_format,
                "columns": parsed.columns,
                "row_count": len(parsed.records),
            },
            status=AcquisitionStatus.ACQUIRED.value,
            selected_count=1,
            acquired_count=1,
            failed_count=0,
            rejected_count=0,
            started_at=started_at,
            completed_at=started_at,
            error_summary=parsed.warnings,
        )
        self._repo.create_run(run)

        item_uuid = uuid.uuid4()
        run_dir = f"01_research/acquisitions/{run.id}"
        raw_rel = f"{run_dir}/imported/{parsed.filename}"
        records_rel = f"{run_dir}/imported/records.jsonl"
        prov_rel = f"{run_dir}/items/{item_uuid}.provenance.json"
        manifest_rel = f"{run_dir}/provenance_manifest.json"

        created_paths: list[str] = []
        try:
            self._storage.save_file(slug, raw_rel, raw_bytes, overwrite=False)
            created_paths.append(raw_rel)
            jsonl_lines = (
                "\n".join(json.dumps(r, ensure_ascii=False) for r in parsed.records) + "\n"
            )
            self._storage.save_file(slug, records_rel, jsonl_lines, overwrite=False)
            created_paths.append(records_rel)

            lic = classify_license_evidence(
                reported_license_id=None,
                reported_license_url=None,
                attribution_text=None,
            )
            prov = ProvenanceRecord(
                source_item_id=str(item_uuid),
                provider="local_import",
                provider_item_id=f"{parsed.filename}@{run.id}",
                source_page_url=None,
                original_media_url=None,
                retrieved_at=started_at,
                creator=None,
                title=parsed.filename,
                description=(
                    f"Local {parsed.file_format.upper()} import ({len(parsed.records)} rows)."
                ),
                reported_license_id=None,
                reported_license_url=None,
                attribution_text=None,
                source_metadata={
                    "original_filename": parsed.filename,
                    "file_format": parsed.file_format,
                    "columns": parsed.columns,
                    "row_count": len(parsed.records),
                    "malformed_row_count": parsed.malformed_row_count,
                    "records_path": records_rel,
                    "warnings": parsed.warnings,
                },
                media_type="dataset",
                mime_type=f"application/{parsed.file_format}",
                file_size_bytes=parsed.file_size_bytes,
                sha256=parsed.sha256,
                project_id=str(project_id),
                acquisition_run_id=str(run.id),
                relative_storage_path=raw_rel,
                license_evidence_status=LicenseEvidenceStatus.UNKNOWN,
                classification_summary=lic.classification_summary,
                rights_review_required=True,
                commercial_ready=False,
                release_ready=False,
                origin="sourced",
            )
            self._storage.save_file(
                slug,
                prov_rel,
                json.dumps(prov.model_dump(mode="json"), indent=2, ensure_ascii=False),
                overwrite=False,
            )
            created_paths.append(prov_rel)

            manifest = AcquisitionRunManifest(
                acquisition_run_id=str(run.id),
                project_id=str(project_id),
                provider="local_import",
                status=AcquisitionStatus.ACQUIRED.value,
                selected_count=1,
                acquired_count=1,
                failed_count=0,
                rejected_count=0,
                started_at=started_at,
                completed_at=started_at,
                items=[prov],
                errors=parsed.warnings,
                commercial_ready=False,
                release_ready=False,
            )
            manifest_meta = self._storage.save_file(
                slug,
                manifest_rel,
                json.dumps(manifest.model_dump(mode="json"), indent=2, ensure_ascii=False),
                overwrite=False,
            )
            created_paths.append(manifest_rel)
            run.manifest_path = manifest_rel
            run.manifest_sha256 = manifest_meta.sha256

            self._repo.add_item(
                AcquiredSourceItem(
                    id=item_uuid,
                    project_id=project_id,
                    acquisition_run_id=run.id,
                    provider="local_import",
                    provider_item_id=parsed.filename,
                    title=parsed.filename,
                    media_type="dataset",
                    mime_type=f"application/{parsed.file_format}",
                    acquisition_status=AcquisitionStatus.ACQUIRED.value,
                    license_evidence_status=LicenseEvidenceStatus.UNKNOWN.value,
                    rights_review_required=True,
                    commercial_ready=False,
                    release_ready=False,
                    relative_storage_path=raw_rel,
                    provenance_path=prov_rel,
                    file_checksum=parsed.sha256,
                    file_size_bytes=parsed.file_size_bytes,
                    source_metadata=prov.source_metadata,
                    provenance_metadata=prov.model_dump(mode="json"),
                )
            )
            self._db.commit()
            self._db.refresh(run)
        except Exception as exc:
            self._db.rollback()
            cleanup_failures = _rollback_created_files(self._storage, slug, created_paths)
            if cleanup_failures:
                raise LocalImportError(
                    f"Local import failed ({exc}) and cleanup failed for paths "
                    f"{cleanup_failures}."
                ) from exc
            raise LocalImportError(
                f"Local import failed ({exc}); newly created files were rolled back."
            ) from exc

        return LocalImportReport(
            acquisition_run_id=str(run.id),
            source_item_id=str(item_uuid),
            original_filename=parsed.filename,
            file_format=parsed.file_format,
            sha256=parsed.sha256,
            file_size_bytes=parsed.file_size_bytes,
            row_count=len(parsed.records),
            malformed_row_count=parsed.malformed_row_count,
            columns=parsed.columns,
            warnings=parsed.warnings,
            relative_storage_path=raw_rel,
            provenance_manifest_path=manifest_rel,
            license_evidence_status=LicenseEvidenceStatus.UNKNOWN,
            rights_review_required=True,
            commercial_ready=False,
            release_ready=False,
        )
