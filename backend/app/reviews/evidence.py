"""Evidence collection and cryptographic verification for Phase 6 review cases."""

import hashlib
import json
import uuid
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy.orm import Session

from app.database.models.acquisition import AcquiredSourceItem
from app.database.models.project import Project
from app.database.models.workflow_run import WorkflowRun
from app.exporting.review_package_generator import ReviewPackageGenerator
from app.reviews.exceptions import EvidenceIntegrityError, ReviewNotFoundError
from app.reviews.models import VerifiedEvidenceBundle
from app.storage import FileNotFoundStorageError, StorageService
from app.storage.path_manager import workflow_artifact_prefix


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _safe_rel_path(rel_path: str) -> str:
    clean = rel_path.replace("\\", "/").strip()
    if not clean or clean.startswith("/") or ".." in PurePosixPath(clean).parts:
        raise EvidenceIntegrityError(f"Unsafe relative artifact path in manifest: {rel_path!r}")
    return clean


def _extract_record_dependencies(rec: dict[str, Any]) -> set[str]:
    """Extract normalized upstream source dependency references from an exported record."""
    deps: set[str] = set()
    dep_keys = (
        "source_item_id",
        "acquired_source_item_id",
        "source_url",
        "upstream_source",
        "source_item_ids",
        "acquired_source_item_ids",
        "source_urls",
        "upstream_sources",
    )
    for key in dep_keys:
        raw = rec.get(key)
        if isinstance(raw, str) and raw.strip():
            deps.add(raw.strip())
        elif isinstance(raw, list):
            for entry in raw:
                if isinstance(entry, str) and entry.strip():
                    deps.add(entry.strip())
    return deps


class EvidenceCollector:
    """Collects and verifies immutable export, quality, benchmark, and provenance evidence."""

    def __init__(self, db: Session, storage: StorageService) -> None:
        self._db = db
        self._storage = storage

    def collect(
        self,
        *,
        project_id: uuid.UUID,
        workflow_run_id: uuid.UUID,
        export_version: int,
    ) -> VerifiedEvidenceBundle:
        """Load and verify all stored artifacts for an exact workflow export version."""
        project = self._db.get(Project, project_id)
        if project is None:
            raise ReviewNotFoundError(f"Project {project_id} not found.")
        run = self._db.get(WorkflowRun, workflow_run_id)
        if run is None:
            raise ReviewNotFoundError(f"WorkflowRun {workflow_run_id} not found.")
        if run.project_id != project.id:
            raise EvidenceIntegrityError(
                f"WorkflowRun {workflow_run_id} does not belong to project {project_id}."
            )

        prefix = workflow_artifact_prefix(str(run.id))
        version_dir = f"{prefix}07_packaging/v{export_version}"
        manifest_path = f"{version_dir}/export_manifest.json"

        try:
            manifest_bytes = self._storage.read_file(project.slug, manifest_path)
        except FileNotFoundStorageError as exc:
            raise ReviewNotFoundError(
                f"Export version v{export_version} manifest not found for workflow {run.id}."
            ) from exc

        manifest_checksum = _sha256_bytes(manifest_bytes)
        try:
            manifest = json.loads(manifest_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise EvidenceIntegrityError(
                f"Corrupt export manifest at {manifest_path!r}: {exc}"
            ) from exc

        if not isinstance(manifest, dict):
            raise EvidenceIntegrityError(f"Export manifest at {manifest_path!r} is not an object.")

        if str(manifest.get("project_id", "")) != str(project.id):
            raise EvidenceIntegrityError("Export manifest project_id mismatch.")
        if str(manifest.get("workflow_id", "")) != str(run.id):
            raise EvidenceIntegrityError("Export manifest workflow_id mismatch.")
        if int(manifest.get("export_version", -1)) != export_version:
            raise EvidenceIntegrityError("Export manifest export_version mismatch.")

        integrity_errors: list[str] = []
        missing_mandatory: list[str] = []

        # Verify every exported file listed in manifest
        raw_files = manifest.get("files") or []
        if not isinstance(raw_files, list) or not raw_files:
            integrity_errors.append("Export manifest contains no exported files.")

        file_digest_pairs: list[tuple[str, str]] = []
        exported_jsonl_paths: list[str] = []
        for entry in raw_files:
            if not isinstance(entry, dict):
                integrity_errors.append("Malformed file entry in export manifest.")
                continue
            rel = _safe_rel_path(str(entry.get("relative_path") or ""))
            expected_sha = str(entry.get("sha256_checksum") or "")
            expected_size = int(entry.get("file_size") or 0)
            try:
                content = self._storage.read_file(project.slug, rel)
            except FileNotFoundStorageError:
                integrity_errors.append(f"Missing exported file: {rel}")
                continue
            actual_sha = _sha256_bytes(content)
            if actual_sha != expected_sha:
                integrity_errors.append(
                    f"Checksum mismatch for {rel}: expected {expected_sha}, got {actual_sha}."
                )
            if len(content) != expected_size:
                integrity_errors.append(
                    f"Size mismatch for {rel}: expected {expected_size}, got {len(content)}."
                )
            file_digest_pairs.append((rel, actual_sha))
            if rel.endswith(".jsonl"):
                exported_jsonl_paths.append(rel)

        dataset_checksum = _sha256_bytes(
            json.dumps(sorted(file_digest_pairs), separators=(",", ":")).encode("utf-8")
        )
        export_digest = str(
            manifest.get("export_spec_digest")
            or _sha256_bytes(
                json.dumps(
                    {
                        "manifest_checksum": manifest_checksum,
                        "dataset_checksum": dataset_checksum,
                        "export_version": export_version,
                        "schema_id": manifest.get("schema_id"),
                        "schema_version": manifest.get("schema_version"),
                    },
                    sort_keys=True,
                ).encode("utf-8")
            )
        )

        # Dataset card
        card_ref = str(manifest.get("dataset_card_ref") or f"{version_dir}/README.md")
        dataset_card_present = False
        dataset_card_excerpt: str | None = None
        try:
            card_bytes = self._storage.read_file(project.slug, _safe_rel_path(card_ref))
            dataset_card_present = len(card_bytes.strip()) > 0
            dataset_card_excerpt = card_bytes.decode("utf-8", errors="replace")[:1000]
        except FileNotFoundStorageError:
            missing_mandatory.append("dataset_card")

        # Schema summary
        schema_summary: dict[str, Any] = {
            "schema_id": manifest.get("schema_id"),
            "schema_version": manifest.get("schema_version"),
        }
        schema_rel = f"{version_dir}/huggingface/schema.json"
        try:
            schema_bytes = self._storage.read_file(project.slug, schema_rel)
            schema_summary["schema_definition"] = json.loads(schema_bytes.decode("utf-8"))
        except (FileNotFoundStorageError, json.JSONDecodeError, UnicodeDecodeError):
            pass

        # Validation, deduplication, benchmark, split reports
        output_summary = dict(run.output_summary or {})
        validation_report = self._read_optional_report(
            project.slug,
            manifest.get("validation_report_ref"),
            fallback=output_summary.get("validation_result"),
            integrity_errors=integrity_errors,
            label="validation_report",
        )
        if validation_report is None:
            missing_mandatory.append("validation_report")

        dedup_report = output_summary.get("deduplication_result")
        benchmark_report = self._read_optional_report(
            project.slug,
            manifest.get("benchmark_report_ref"),
            fallback=output_summary.get("benchmark_result"),
            integrity_errors=integrity_errors,
            label="benchmark_report",
        )
        split_report = None
        if manifest.get("split_counts"):
            split_report = {"split_counts": manifest.get("split_counts")}
            if isinstance(benchmark_report, dict) and "leakage" in benchmark_report:
                split_report["leakage"] = benchmark_report["leakage"]

        # Provenance & acquired sources represented in this export
        provenance_summary = dict(manifest.get("provenance_summary") or {})
        raw_acq_ids: list[str] = []
        for raw_id in list(run.acquired_source_item_ids or []) + list(
            provenance_summary.get("acquired_source_item_ids") or []
        ):
            sid = str(raw_id).strip()
            if sid and sid not in raw_acq_ids:
                raw_acq_ids.append(sid)

        acquired_sources: list[dict[str, Any]] = []
        for sid in raw_acq_ids:
            try:
                item_uuid = uuid.UUID(sid)
            except ValueError:
                integrity_errors.append(f"Invalid acquired source item UUID: {sid!r}")
                continue
            item = self._db.get(AcquiredSourceItem, item_uuid)
            if item is None:
                integrity_errors.append(f"Missing acquired source item {sid} referenced by export.")
                continue
            if item.project_id != project.id:
                integrity_errors.append(
                    f"Cross-project acquired source item {sid} referenced by export."
                )
                continue
            prov_verified, prov_error = self._verify_acquired_source_item(project.slug, item)
            if prov_error:
                integrity_errors.append(
                    f"Source verification failed for {item.provider_item_id}: {prov_error}"
                )

            acquired_sources.append(
                {
                    "acquired_source_item_id": str(item.id),
                    "acquisition_run_id": str(item.acquisition_run_id),
                    "provider": item.provider,
                    "provider_item_id": item.provider_item_id,
                    "title": item.title,
                    "creator": item.creator,
                    "source_page_url": item.source_page_url,
                    "original_media_url": item.original_media_url,
                    "reported_license": (item.provenance_metadata or {}).get("reported_license_id"),
                    "license_evidence_status": item.license_evidence_status,
                    "provenance_path": item.provenance_path,
                    "file_checksum": item.file_checksum,
                    "provenance_verified": prov_verified,
                    "provenance_error": prov_error,
                }
            )

        # Inspect every exported JSONL record for source-dependency claims and reconcile
        ref_to_item_id: dict[str, str] = {}
        for src in acquired_sources:
            src_id = str(src["acquired_source_item_id"])
            for key in (
                "acquired_source_item_id",
                "provider_item_id",
                "source_page_url",
                "original_media_url",
            ):
                val = src.get(key)
                if isinstance(val, str) and val.strip():
                    ref_to_item_id[val.strip()] = src_id

        discovered_deps: set[str] = set()
        export_scan_errors: list[str] = []
        for jsonl_rel in exported_jsonl_paths:
            try:
                jsonl_bytes = self._storage.read_file(project.slug, jsonl_rel)
                text = jsonl_bytes.decode("utf-8")
            except FileNotFoundStorageError:
                err = f"Exported JSONL file missing during dependency scan: {jsonl_rel}"
                export_scan_errors.append(err)
                integrity_errors.append(err)
                continue
            except UnicodeDecodeError as exc:
                err = f"Exported JSONL file {jsonl_rel} is not valid UTF-8: {exc}"
                export_scan_errors.append(err)
                integrity_errors.append(err)
                continue

            for line_no, raw_line in enumerate(text.splitlines(), start=1):
                line = raw_line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except json.JSONDecodeError as exc:
                    err = f"Malformed JSONL record in {jsonl_rel} line {line_no}: {exc}"
                    export_scan_errors.append(err)
                    integrity_errors.append(err)
                    continue
                if not isinstance(rec, dict):
                    err = f"Non-object JSONL record in {jsonl_rel} line {line_no}."
                    export_scan_errors.append(err)
                    integrity_errors.append(err)
                    continue
                discovered_deps.update(_extract_record_dependencies(rec))

        referenced_ids: set[str] = set()
        undeclared_deps: list[str] = []
        for dep in sorted(discovered_deps):
            matched_id = ref_to_item_id.get(dep)
            if matched_id is not None:
                referenced_ids.add(matched_id)
            else:
                undeclared_deps.append(dep)

        if discovered_deps:
            export_referenced_source_item_ids = sorted(referenced_ids)
        else:
            export_referenced_source_item_ids = [
                str(s["acquired_source_item_id"]) for s in acquired_sources
            ]

        synthetic_has_source_dependency = len(undeclared_deps) > 0
        for dep in undeclared_deps:
            integrity_errors.append(
                f"Undeclared or unverified source dependency in exported record: {dep!r}"
            )

        synthetic_only = (
            len(acquired_sources) == 0
            and len(raw_acq_ids) == 0
            and not synthetic_has_source_dependency
        )

        # ChatGPT review package & imported result / acceptance
        review_pkg_checksum: str | None = None
        pkg_zip_path = ReviewPackageGenerator.scoped_path(
            str(run.id), ReviewPackageGenerator.PACKAGE_NAME, export_version=export_version
        )
        try:
            pkg_bytes = self._storage.read_file(project.slug, pkg_zip_path)
            review_pkg_checksum = _sha256_bytes(pkg_bytes)
        except FileNotFoundStorageError:
            pass

        chatgpt_imported: dict[str, Any] | None = None
        result_path = ReviewPackageGenerator.scoped_path(
            str(run.id), ReviewPackageGenerator.RESULT_NAME, export_version=export_version
        )
        try:
            res_bytes = self._storage.read_file(project.slug, result_path)
            chatgpt_imported = json.loads(res_bytes.decode("utf-8"))
        except (FileNotFoundStorageError, UnicodeDecodeError, json.JSONDecodeError):
            pass

        chatgpt_acceptance: dict[str, Any] | None = None
        acc_path = ReviewPackageGenerator.scoped_path(
            str(run.id), ReviewPackageGenerator.ACCEPTANCE_NAME, export_version=export_version
        )
        try:
            acc_bytes = self._storage.read_file(project.slug, acc_path)
            chatgpt_acceptance = json.loads(acc_bytes.decode("utf-8"))
        except (FileNotFoundStorageError, UnicodeDecodeError, json.JSONDecodeError):
            pass

        integrity_verified = len(integrity_errors) == 0 and len(missing_mandatory) == 0

        return VerifiedEvidenceBundle(
            project_id=str(project.id),
            project_slug=project.slug,
            workflow_run_id=str(run.id),
            export_version=export_version,
            export_digest=export_digest,
            manifest_path=manifest_path,
            manifest_checksum=manifest_checksum,
            dataset_checksum=dataset_checksum,
            review_package_checksum=review_pkg_checksum,
            integrity_verified=integrity_verified,
            integrity_errors=integrity_errors,
            missing_mandatory_reports=missing_mandatory,
            export_manifest=manifest,
            dataset_card_present=dataset_card_present,
            dataset_card_excerpt=dataset_card_excerpt,
            schema_summary=schema_summary,
            validation_report=validation_report,
            deduplication_report=dedup_report if isinstance(dedup_report, dict) else None,
            benchmark_report=benchmark_report,
            split_report=split_report,
            provenance_summary=provenance_summary,
            acquired_sources=acquired_sources,
            export_referenced_source_item_ids=export_referenced_source_item_ids,
            export_scan_errors=export_scan_errors,
            synthetic_only=synthetic_only,
            synthetic_has_source_dependency=synthetic_has_source_dependency,
            chatgpt_review_imported=chatgpt_imported,
            chatgpt_review_acceptance=chatgpt_acceptance,
        )

    def _read_optional_report(
        self,
        project_slug: str,
        ref: Any,
        *,
        fallback: Any,
        integrity_errors: list[str],
        label: str,
    ) -> dict[str, Any] | None:
        if isinstance(ref, str) and ref.strip():
            try:
                raw = self._storage.read_file(project_slug, _safe_rel_path(ref))
                parsed = json.loads(raw.decode("utf-8"))
                if isinstance(parsed, dict):
                    return parsed
            except FileNotFoundStorageError:
                integrity_errors.append(f"Referenced {label} not found: {ref}")
                return None
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                integrity_errors.append(f"Corrupt {label} at {ref}: {exc}")
                return None
        if isinstance(fallback, dict) and fallback:
            return fallback
        return None

    def _verify_acquired_source_item(
        self, project_slug: str, item: AcquiredSourceItem
    ) -> tuple[bool, str | None]:
        """Verify actual acquired asset bytes, size, checksum, and provenance metadata."""
        if not item.relative_storage_path or not item.relative_storage_path.strip():
            return False, "Missing relative_storage_path on acquired source item."
        if not item.file_checksum or len(item.file_checksum.strip()) != 64:
            return False, "Missing or invalid file_checksum on acquired source item."
        if not item.provenance_path or not item.provenance_path.strip():
            return False, "Missing provenance_path on acquired source item."

        try:
            asset_rel = _safe_rel_path(item.relative_storage_path)
            prov_rel = _safe_rel_path(item.provenance_path)
        except EvidenceIntegrityError as exc:
            return False, str(exc)

        try:
            asset_bytes = self._storage.read_file(project_slug, asset_rel)
        except FileNotFoundStorageError:
            return False, f"Missing acquired asset file: {asset_rel}"

        actual_sha = _sha256_bytes(asset_bytes)
        if actual_sha != item.file_checksum:
            return (
                False,
                f"Acquired asset SHA-256 mismatch for {asset_rel}: "
                f"expected {item.file_checksum}, got {actual_sha}.",
            )
        if len(asset_bytes) != item.file_size_bytes:
            return (
                False,
                f"Acquired asset size mismatch for {asset_rel}: "
                f"expected {item.file_size_bytes}, got {len(asset_bytes)}.",
            )

        try:
            prov_bytes = self._storage.read_file(project_slug, prov_rel)
            prov_json = json.loads(prov_bytes.decode("utf-8"))
        except FileNotFoundStorageError:
            return False, f"Missing provenance file: {prov_rel}"
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            return False, f"Corrupt provenance file {prov_rel}: {exc}"

        if not isinstance(prov_json, dict):
            return False, f"Provenance file {prov_rel} is not a JSON object."
        required_identity = {
            "source_item_id": str(item.id),
            "project_id": str(item.project_id),
            "acquisition_run_id": str(item.acquisition_run_id),
            "provider": item.provider,
            "provider_item_id": item.provider_item_id,
            "relative_storage_path": asset_rel,
            "sha256": item.file_checksum,
        }
        for field_name, expected_val in required_identity.items():
            raw_val = prov_json.get(field_name)
            if raw_val is None or str(raw_val).strip() == "":
                return False, f"Provenance missing required identity field {field_name!r}."
            if str(raw_val) != expected_val:
                return (
                    False,
                    f"Provenance {field_name} mismatch: expected {expected_val!r}, "
                    f"got {str(raw_val)!r}.",
                )

        return True, None
