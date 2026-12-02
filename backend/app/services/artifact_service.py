"""Service layer for workflow-scoped DatasetArtifact persistence, integrity, and reports."""

import hashlib
import json
import mimetypes
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.database.models import ArtifactType, DatasetArtifact, Project, WorkflowRun
from app.database.repositories import (
    DatasetArtifactRepository,
    ProjectRepository,
    WorkflowRepository,
)
from app.exporting import (
    ImportedReviewEnvelope,
    ReviewAcceptanceRecord,
    ReviewAcceptanceRequest,
    ReviewPackageError,
    ReviewPackageGenerator,
)
from app.storage import LocalStorage, StorageService, workflow_artifact_prefix
from app.storage.exceptions import FileNotFoundStorageError, PathTraversalError

_BLOCKED_DOWNLOAD_PATTERNS = (
    ".db",
    ".sqlite",
    ".sqlite3",
    ".env",
    "secret",
    "api_key",
    "credential",
)


class ArtifactNotFoundError(Exception):
    """Raised when a requested artifact does not exist."""


class ArtifactSecurityError(Exception):
    """Raised when a download targets a forbidden or unsafe path."""


class ArtifactIntegrityError(Exception):
    """Raised when a stored artifact file's SHA-256 does not match its DB checksum."""


def _guess_mime_type(relative_path: str) -> str:
    lower = relative_path.lower()
    if lower.endswith(".jsonl"):
        return "application/x-ndjson"
    if lower.endswith(".parquet"):
        return "application/vnd.apache.parquet"
    if lower.endswith(".md"):
        return "text/markdown"
    if lower.endswith(".zip"):
        return "application/zip"
    if lower.endswith(".json"):
        return "application/json"
    guessed, _ = mimetypes.guess_type(relative_path)
    return guessed or "application/octet-stream"


class ArtifactService:
    """Manages workflow-scoped DatasetArtifact rows, download integrity, and reports."""

    def __init__(self, db: Session, storage: StorageService) -> None:
        self._db = db
        self._storage = storage
        self._artifacts = DatasetArtifactRepository(db)
        self._projects = ProjectRepository(db)
        self._workflows = WorkflowRepository(db)

    def register_workspace_file(
        self,
        *,
        project_id: uuid.UUID,
        project_slug: str,
        workflow_run_id: uuid.UUID,
        artifact_type: ArtifactType,
        artifact_format: str,
        relative_path: str,
        record_count: int | None = None,
        summary_metadata: dict[str, Any] | None = None,
    ) -> DatasetArtifact:
        """Read file bytes from StorageService, compute SHA-256, and upsert DatasetArtifact."""
        raw = self._storage.read_file(project_slug, relative_path)
        sha = hashlib.sha256(raw).hexdigest()
        filename = Path(relative_path).name
        artifact = self._artifacts.upsert_artifact(
            project_id=project_id,
            workflow_run_id=workflow_run_id,
            artifact_type=artifact_type,
            artifact_format=artifact_format,
            relative_path=relative_path,
            filename=filename,
            mime_type=_guess_mime_type(relative_path),
            file_size=len(raw),
            sha256_checksum=sha,
            record_count=record_count,
            summary_metadata=summary_metadata,
        )
        self._db.commit()
        return artifact

    def _list_export_manifest_versions(
        self, project_slug: str, prefix: str
    ) -> dict[int, str]:
        """Return mapping of export_version -> export_manifest.json relative path."""
        packaging_prefix = f"{prefix}07_packaging"
        try:
            files = self._storage.list_files(project_slug, packaging_prefix)
        except Exception:
            return {}

        versions: dict[int, str] = {}
        for f in files:
            rel = f.relative_path
            if not rel.endswith("/export_manifest.json") or "/huggingface/" in rel:
                continue
            for part in rel.split("/"):
                if part.startswith("v") and part[1:].isdigit():
                    versions[int(part[1:])] = rel
                    break
        return dict(sorted(versions.items()))

    def _find_latest_export_manifest_path(self, project_slug: str, prefix: str) -> str | None:
        """Find the latest versioned export_manifest.json under workflow packaging."""
        versions = self._list_export_manifest_versions(project_slug, prefix)
        if not versions:
            return None
        return versions[max(versions.keys())]

    def sync_workflow_artifacts(
        self,
        *,
        project_id: uuid.UUID,
        project_slug: str,
        workflow_run_id: uuid.UUID,
        validation_summary: dict[str, Any] | None = None,
        deduplication_summary: dict[str, Any] | None = None,
        benchmark_summary: dict[str, Any] | None = None,
        export_summary: dict[str, Any] | None = None,
    ) -> list[DatasetArtifact]:
        """Idempotently register all workflow-scoped Phase 3 artifacts that exist."""
        wf_id_str = str(workflow_run_id)
        prefix = workflow_artifact_prefix(wf_id_str)
        candidates: list[tuple[ArtifactType, str, str, int | None, dict[str, Any]]] = [
            (
                ArtifactType.GENERATION,
                "jsonl",
                f"{prefix}03_generation/rejected/duplicate_records.jsonl",
                None,
                deduplication_summary or {},
            ),
            (
                ArtifactType.QUALITY,
                "json",
                f"{prefix}04_quality/validation_report.json",
                (validation_summary or {}).get("total_records"),
                validation_summary or {},
            ),
            (
                ArtifactType.QUALITY,
                "markdown",
                f"{prefix}04_quality/validation_report.md",
                None,
                {},
            ),
            (
                ArtifactType.QUALITY,
                "json",
                f"{prefix}04_quality/deduplication_report.json",
                (deduplication_summary or {}).get("accepted_record_count"),
                deduplication_summary or {},
            ),
            (
                ArtifactType.QUALITY,
                "json",
                f"{prefix}06_audit/deduplication_audit.json",
                None,
                {},
            ),
            (
                ArtifactType.BENCHMARK,
                "json",
                f"{prefix}05_benchmark/dataset_profile.json",
                (benchmark_summary or {}).get("total_records"),
                {},
            ),
            (
                ArtifactType.BENCHMARK,
                "json",
                f"{prefix}05_benchmark/benchmark_report.json",
                (benchmark_summary or {}).get("total_records"),
                benchmark_summary or {},
            ),
            (
                ArtifactType.BENCHMARK,
                "markdown",
                f"{prefix}05_benchmark/benchmark_report.md",
                None,
                {},
            ),
            (
                ArtifactType.PACKAGING,
                "json",
                f"{prefix}07_packaging/export_handoff_manifest.json",
                None,
                export_summary or {},
            ),
        ]

        versions_map = self._list_export_manifest_versions(project_slug, prefix)
        for export_ver, manifest_rel in versions_map.items():
            candidates.append(
                (
                    ArtifactType.CHATGPT_REVIEW,
                    "zip",
                    ReviewPackageGenerator.scoped_path(
                        wf_id_str,
                        ReviewPackageGenerator.PACKAGE_NAME,
                        export_version=export_ver,
                    ),
                    None,
                    {"export_version": export_ver},
                )
            )
            candidates.append(
                (
                    ArtifactType.CHATGPT_REVIEW,
                    "json",
                    ReviewPackageGenerator.scoped_path(
                        wf_id_str,
                        ReviewPackageGenerator.SCHEMA_NAME,
                        export_version=export_ver,
                    ),
                    None,
                    {"export_version": export_ver},
                )
            )
            try:
                manifest_raw = self._storage.read_file(project_slug, manifest_rel)
                manifest_data = json.loads(manifest_raw.decode("utf-8"))
                card_ref = manifest_data.get("dataset_card_ref")
                if isinstance(card_ref, str) and card_ref:
                    candidates.append(
                        (
                            ArtifactType.PACKAGING,
                            "markdown",
                            card_ref,
                            None,
                            {"export_version": export_ver},
                        )
                    )
                candidates.append(
                    (
                        ArtifactType.PACKAGING,
                        "json",
                        manifest_rel,
                        None,
                        {"export_version": export_ver, **(export_summary or {})},
                    )
                )
                for finfo in manifest_data.get("files", []):
                    rel = str(finfo.get("relative_path", ""))
                    fmt = str(finfo.get("format", "unknown"))
                    rec_count = finfo.get("record_count")
                    if rel:
                        candidates.append(
                            (
                                ArtifactType.PACKAGING,
                                fmt,
                                rel,
                                int(rec_count) if rec_count is not None else None,
                                {
                                    "split": finfo.get("split", "full"),
                                    "export_version": export_ver,
                                },
                            )
                        )
            except Exception:
                pass

        registered: list[DatasetArtifact] = []
        seen_paths: set[str] = set()
        for art_type, art_fmt, rel_path, rec_count, meta in candidates:
            if rel_path in seen_paths:
                continue
            seen_paths.add(rel_path)
            try:
                raw = self._storage.read_file(project_slug, rel_path)
            except (FileNotFoundStorageError, PathTraversalError):
                continue
            sha = hashlib.sha256(raw).hexdigest()
            artifact = self._artifacts.upsert_artifact(
                project_id=project_id,
                workflow_run_id=workflow_run_id,
                artifact_type=art_type,
                artifact_format=art_fmt,
                relative_path=rel_path,
                filename=Path(rel_path).name,
                mime_type=_guess_mime_type(rel_path),
                file_size=len(raw),
                sha256_checksum=sha,
                record_count=rec_count,
                summary_metadata=meta,
            )
            registered.append(artifact)

        self._db.commit()
        return registered

    def list_project_artifacts(self, project_id: uuid.UUID) -> list[DatasetArtifact]:
        project = self._projects.get_by_id(project_id)
        if project is None:
            raise ArtifactNotFoundError(f"Project {project_id} not found")
        return self._artifacts.list_by_project(project_id)

    def get_artifact(self, artifact_id: uuid.UUID) -> DatasetArtifact:
        artifact = self._artifacts.get_by_id(artifact_id)
        if artifact is None:
            raise ArtifactNotFoundError(f"Artifact {artifact_id} not found")
        return artifact

    def get_downloadable_artifact(
        self, artifact_id: uuid.UUID
    ) -> tuple[DatasetArtifact, bytes]:
        """Validate safety and SHA-256 integrity of artifact before returning bytes."""
        artifact = self.get_artifact(artifact_id)
        lower_path = artifact.relative_path.lower()
        if any(pat in lower_path for pat in _BLOCKED_DOWNLOAD_PATTERNS):
            raise ArtifactSecurityError(
                f"Artifact {artifact.relative_path!r} is restricted from download."
            )

        project = self._projects.get_by_id(artifact.project_id)
        if project is None:
            raise ArtifactNotFoundError(f"Project {artifact.project_id} not found")

        backend = getattr(self._storage, "_backend", None)
        if isinstance(backend, LocalStorage):
            resolved = backend.path_manager.resolve_safe_path(
                project.slug, artifact.relative_path
            )
            if not resolved.is_file():
                raise ArtifactNotFoundError(
                    f"Artifact file {artifact.relative_path!r} missing from workspace"
                )
            data = resolved.read_bytes()
        else:
            try:
                data = self._storage.read_file(project.slug, artifact.relative_path)
            except FileNotFoundStorageError as exc:
                raise ArtifactNotFoundError(str(exc)) from exc

        actual_sha = hashlib.sha256(data).hexdigest()
        if actual_sha != artifact.sha256_checksum:
            raise ArtifactIntegrityError(
                f"Integrity mismatch for artifact {artifact.id}: "
                f"expected sha256={artifact.sha256_checksum}, actual={actual_sha}"
            )
        return artifact, data

    def _get_workflow_and_project(self, workflow_run_id: uuid.UUID) -> tuple[WorkflowRun, Project]:
        run = self._workflows.get_by_id(workflow_run_id)
        if run is None:
            raise ArtifactNotFoundError(f"Workflow {workflow_run_id} not found")
        project = self._projects.get_by_id(run.project_id)
        if project is None:
            raise ArtifactNotFoundError(f"Project {run.project_id} not found")
        return run, project

    def _read_json_optional(self, project_slug: str, relative_path: str) -> dict[str, Any] | None:
        try:
            raw = self._storage.read_file(project_slug, relative_path)
            parsed = json.loads(raw.decode("utf-8"))
            return parsed if isinstance(parsed, dict) else None
        except Exception:
            return None

    def get_workflow_quality(self, workflow_run_id: uuid.UUID) -> dict[str, Any]:
        run, project = self._get_workflow_and_project(workflow_run_id)
        prefix = workflow_artifact_prefix(str(run.id))
        validation_report = self._read_json_optional(
            project.slug, f"{prefix}04_quality/validation_report.json"
        )
        deduplication_report = self._read_json_optional(
            project.slug, f"{prefix}04_quality/deduplication_report.json"
        )
        return {
            "workflow_run_id": str(run.id),
            "project_id": str(project.id),
            "status": run.status.value,
            "validation_report": validation_report,
            "deduplication_report": deduplication_report,
        }

    def get_workflow_benchmark(self, workflow_run_id: uuid.UUID) -> dict[str, Any]:
        run, project = self._get_workflow_and_project(workflow_run_id)
        prefix = workflow_artifact_prefix(str(run.id))
        benchmark_report = self._read_json_optional(
            project.slug, f"{prefix}05_benchmark/benchmark_report.json"
        )
        dataset_profile = self._read_json_optional(
            project.slug, f"{prefix}05_benchmark/dataset_profile.json"
        )
        return {
            "workflow_run_id": str(run.id),
            "project_id": str(project.id),
            "status": run.status.value,
            "benchmark_report": benchmark_report,
            "dataset_profile": dataset_profile,
        }

    def get_workflow_exports(
        self,
        workflow_run_id: uuid.UUID,
        *,
        export_version: int | None = None,
    ) -> dict[str, Any]:
        run, project = self._get_workflow_and_project(workflow_run_id)
        wf_id = str(run.id)
        prefix = workflow_artifact_prefix(wf_id)
        versions_map = self._list_export_manifest_versions(project.slug, prefix)
        available_versions = sorted(versions_map.keys())
        target_version = (
            export_version
            if export_version is not None
            else (available_versions[-1] if available_versions else 1)
        )
        manifest_rel = versions_map.get(target_version)
        manifest = (
            self._read_json_optional(project.slug, manifest_rel)
            if manifest_rel is not None
            else None
        )
        review_envelope = self._read_json_optional(
            project.slug,
            ReviewPackageGenerator.scoped_path(
                wf_id, ReviewPackageGenerator.RESULT_NAME, export_version=target_version
            ),
        )
        acceptance_record = self._read_json_optional(
            project.slug,
            ReviewPackageGenerator.scoped_path(
                wf_id, ReviewPackageGenerator.ACCEPTANCE_NAME, export_version=target_version
            ),
        )
        history: list[dict[str, Any]] = []
        try:
            raw_hist = self._storage.read_file(
                project.slug,
                ReviewPackageGenerator.scoped_path(
                    wf_id, ReviewPackageGenerator.HISTORY_NAME, export_version=target_version
                ),
            ).decode("utf-8")
            parsed = json.loads(raw_hist)
            if isinstance(parsed, list):
                history = parsed
        except Exception:
            history = []

        review_package_exists = False
        review_package_checksum: str | None = None
        pkg_rel = ReviewPackageGenerator.scoped_path(
            wf_id, ReviewPackageGenerator.PACKAGE_NAME, export_version=target_version
        )
        try:
            pkg_bytes = self._storage.read_file(project.slug, pkg_rel)
            review_package_exists = True
            review_package_checksum = hashlib.sha256(pkg_bytes).hexdigest()
        except Exception:
            pass

        if (
            acceptance_record is not None
            and review_envelope is not None
            and acceptance_record.get("review_result_id") == review_envelope.get("review_result_id")
            and acceptance_record.get("export_version", target_version) == target_version
            and acceptance_record.get("confirm_operator_reviewed") is True
        ):
            review_state = "review_accepted"
        elif review_envelope is not None:
            review_state = str(
                review_envelope.get("review_state", "review_result_imported_unverified")
            )
        elif review_package_exists:
            review_state = "review_pending"
        else:
            review_state = "not_generated"

        artifacts = self._artifacts.list_by_workflow(workflow_run_id)
        return {
            "workflow_run_id": wf_id,
            "project_id": str(project.id),
            "status": run.status.value,
            "export_version": target_version,
            "available_export_versions": available_versions,
            "export_manifest": manifest,
            "review_package_exists": review_package_exists,
            "review_package_path": pkg_rel if review_package_exists else None,
            "review_package_checksum": review_package_checksum,
            "review_state": review_state,
            "latest_review_result": review_envelope,
            "latest_acceptance": acceptance_record,
            "review_history": history,
            "artifacts": artifacts,
        }

    def import_review_result(
        self,
        workflow_run_id: uuid.UUID,
        payload: dict[str, Any],
    ) -> ImportedReviewEnvelope:
        run, project = self._get_workflow_and_project(workflow_run_id)
        wf_id = str(run.id)
        generator = ReviewPackageGenerator()
        try:
            envelope = generator.validate_and_import_result(
                storage=self._storage,
                project_slug=project.slug,
                workflow_id=wf_id,
                payload=payload,
            )
        except ReviewPackageError:
            raise

        self.register_workspace_file(
            project_id=project.id,
            project_slug=project.slug,
            workflow_run_id=run.id,
            artifact_type=ArtifactType.CHATGPT_REVIEW,
            artifact_format="json",
            relative_path=ReviewPackageGenerator.scoped_path(
                wf_id,
                ReviewPackageGenerator.RESULT_NAME,
                export_version=envelope.export_version,
            ),
            summary_metadata={
                "export_version": envelope.export_version,
                "review_result_id": envelope.review_result_id,
                "review_state": envelope.review_state,
                "verified_by_operator": False,
                "accepted": False,
                "commercial_ready": False,
            },
        )
        return envelope

    def accept_review_result(
        self,
        workflow_run_id: uuid.UUID,
        request: ReviewAcceptanceRequest,
    ) -> ReviewAcceptanceRecord:
        run, project = self._get_workflow_and_project(workflow_run_id)
        wf_id = str(run.id)
        generator = ReviewPackageGenerator()
        try:
            record = generator.accept_review_result(
                storage=self._storage,
                project_slug=project.slug,
                workflow_id=wf_id,
                request=request,
            )
        except ReviewPackageError:
            raise

        self.register_workspace_file(
            project_id=project.id,
            project_slug=project.slug,
            workflow_run_id=run.id,
            artifact_type=ArtifactType.CHATGPT_REVIEW,
            artifact_format="json",
            relative_path=ReviewPackageGenerator.scoped_path(
                wf_id,
                ReviewPackageGenerator.ACCEPTANCE_NAME,
                export_version=record.export_version,
            ),
            summary_metadata={
                "export_version": record.export_version,
                "acceptance_id": record.acceptance_id,
                "review_result_id": record.review_result_id,
                "operator_id": record.operator_id,
                "commercial_ready": False,
                "release_ready": False,
            },
        )
        return record
