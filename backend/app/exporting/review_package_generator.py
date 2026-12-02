"""ChatGPT independent QA review package generator, ZIP safety, and review acceptance."""

import hashlib
import io
import json
import stat
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import ValidationError

from app.exporting._immutable import save_immutable_bytes
from app.exporting.exceptions import ReviewPackageError
from app.exporting.models import (
    ChatGPTReviewResult,
    ImportedReviewEnvelope,
    ReviewAcceptanceRecord,
    ReviewAcceptanceRequest,
    ReviewPackageManifest,
)
from app.registries import DatasetSchemaDefinition
from app.storage import StorageService, workflow_artifact_prefix
from app.storage.exceptions import FileNotFoundStorageError

_FORBIDDEN_PATTERNS = (
    ".env",
    ".db",
    ".sqlite",
    ".sqlite3",
    "secret",
    "api_key",
    "credential",
    "private_key",
)


def _validate_member_name(name: str) -> str:
    """Validate that a ZIP member path is safe, relative, and free of secrets/DB files."""
    if not name or name.startswith("/") or "\\" in name:
        raise ReviewPackageError(f"Unsafe ZIP member path: {name!r}")
    pure = PurePosixPath(name)
    if ".." in pure.parts:
        raise ReviewPackageError(f"Path traversal in ZIP member: {name!r}")
    lowered = name.lower()
    if any(pat in lowered for pat in _FORBIDDEN_PATTERNS):
        raise ReviewPackageError(f"Forbidden sensitive/database file in review package: {name!r}")
    return name


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def safe_extract_zip(
    zip_path: Path,
    dest_dir: Path,
    *,
    max_member_bytes: int = 50 * 1024 * 1024,
    max_total_bytes: int = 100 * 1024 * 1024,
) -> list[Path]:
    """Safely extract a ZIP archive with traversal, symlink, duplicate, and size protections."""
    resolved_dest = dest_dir.resolve()
    resolved_dest.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []
    seen_members: set[str] = set()
    total_uncompressed = 0

    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            member = info.filename
            _validate_member_name(member)

            if member in seen_members:
                raise ReviewPackageError(f"Duplicate ZIP member path: {member!r}")
            seen_members.add(member)

            # Reject symlink entries (Unix mode S_IFLNK in upper 16 bits of external_attr)
            mode = (info.external_attr >> 16) & 0o170000
            if stat.S_ISLNK(mode):
                raise ReviewPackageError(f"Symlink entries are forbidden in ZIP: {member!r}")

            if info.file_size > max_member_bytes:
                raise ReviewPackageError(
                    f"ZIP member {member!r} size {info.file_size} exceeds limit {max_member_bytes}"
                )
            total_uncompressed += info.file_size
            if total_uncompressed > max_total_bytes:
                raise ReviewPackageError(
                    f"ZIP total uncompressed size {total_uncompressed} exceeds limit "
                    f"{max_total_bytes}"
                )

            target = (resolved_dest / member).resolve()
            try:
                target.relative_to(resolved_dest)
            except ValueError as exc:
                raise ReviewPackageError(
                    f"ZIP member {member!r} escapes destination directory"
                ) from exc

            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue

            if target.exists():
                raise ReviewPackageError(
                    f"Refusing to overwrite existing file during ZIP extraction: {member!r}"
                )

            data = zf.read(info.filename)
            if len(data) > max_member_bytes:
                raise ReviewPackageError(
                    f"Decompressed ZIP member {member!r} exceeds limit {max_member_bytes}"
                )
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            extracted.append(target)

    return extracted


class ReviewPackageGenerator:
    """Generates verified, fail-closed ChatGPT QA review ZIPs and manages review lifecycle."""

    PACKAGE_NAME = "08_chatgpt_review/chatgpt_review_package.zip"
    SCHEMA_NAME = "08_chatgpt_review/CHATGPT_REVIEW_RESULT.schema.json"
    RESULT_NAME = "08_chatgpt_review/CHATGPT_REVIEW_RESULT.json"
    ACCEPTANCE_NAME = "08_chatgpt_review/CHATGPT_REVIEW_ACCEPTANCE.json"
    HISTORY_NAME = "08_chatgpt_review/review_history.json"

    @classmethod
    def scoped_path(
        cls,
        workflow_id: str | None,
        relative_name: str,
        *,
        export_version: int | None = None,
    ) -> str:
        """Resolve a workflow-scoped (and optionally export-versioned) review path."""
        prefix = workflow_artifact_prefix(workflow_id)
        if export_version is not None:
            return f"{prefix}07_packaging/v{export_version}/{relative_name}"
        return f"{prefix}{relative_name}"

    def generate(
        self,
        *,
        storage: StorageService,
        project_slug: str,
        workflow_id: str,
        dataset_name: str,
        schema: DatasetSchemaDefinition,
        records: list[dict[str, Any]],
        dataset_card_markdown: str,
        export_manifest_payload: dict[str, Any],
        workflow_metadata: dict[str, Any],
        export_version: int = 1,
        export_manifest_path: str | None = None,
        require_mandatory_reports: bool = True,
        max_size_bytes: int = 100 * 1024 * 1024,
        created_paths: list[str] | None = None,
        package_rel_override: str | None = None,
    ) -> ReviewPackageManifest:
        """Assemble, verify, and persist chatgpt_review_package.zip + schema."""
        created_at = datetime.now(timezone.utc).isoformat()
        prefix = workflow_artifact_prefix(workflow_id)
        entries: dict[str, bytes] = {}

        # 1. Actual candidate dataset JSONL
        jsonl_bytes = (
            "\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in records) + "\n"
            if records
            else ""
        ).encode("utf-8")
        entries["dataset.jsonl"] = jsonl_bytes

        # 2. Schema definition, dataset card, export manifest, and review-result schema
        entries["schema.json"] = json.dumps(
            schema.model_dump(mode="json"), indent=2, ensure_ascii=False
        ).encode("utf-8")
        entries["README.md"] = dataset_card_markdown.encode("utf-8")
        entries["export_manifest.json"] = json.dumps(
            export_manifest_payload, indent=2, ensure_ascii=False
        ).encode("utf-8")

        review_schema_bytes = json.dumps(
            ChatGPTReviewResult.model_json_schema(), indent=2, ensure_ascii=False
        ).encode("utf-8")
        entries["CHATGPT_REVIEW_RESULT.schema.json"] = review_schema_bytes

        # 3. Mandatory workspace reports (fail closed if missing!)
        mandatory_reports = {
            "validation_report.json": f"{prefix}04_quality/validation_report.json",
            "deduplication_report.json": f"{prefix}04_quality/deduplication_report.json",
            "benchmark_report.json": f"{prefix}05_benchmark/benchmark_report.json",
            "deduplication_audit.json": f"{prefix}06_audit/deduplication_audit.json",
        }
        for arc_name, rel_path in mandatory_reports.items():
            try:
                entries[arc_name] = storage.read_file(project_slug, rel_path)
            except FileNotFoundStorageError as exc:
                if require_mandatory_reports:
                    raise ReviewPackageError(
                        f"Missing mandatory report {rel_path!r} for review package generation."
                    ) from exc
                entries[arc_name] = json.dumps(
                    {"status": "unavailable", "source_path": rel_path}, indent=2
                ).encode("utf-8")

        if export_manifest_path is not None:
            try:
                storage.read_file(project_slug, export_manifest_path)
            except FileNotFoundStorageError as exc:
                if require_mandatory_reports:
                    raise ReviewPackageError(
                        f"Missing mandatory export manifest {export_manifest_path!r}."
                    ) from exc

        # 4. Optional workspace evidence (explicitly marked unavailable if absent)
        opt_dup_rel = f"{prefix}03_generation/rejected/duplicate_records.jsonl"
        try:
            entries["duplicate_records.jsonl"] = storage.read_file(project_slug, opt_dup_rel)
        except FileNotFoundStorageError:
            entries["duplicate_records.jsonl"] = b""

        # 5. Provenance & licensing evidence
        entries["provenance_and_licensing.json"] = json.dumps(
            {
                "dataset_name": dataset_name,
                "workflow_id": workflow_id,
                "commercial_ready": False,
                "license_verified": False,
                "provenance_summary": export_manifest_payload.get("provenance_summary", {}),
                "note": "Independent QA review does not constitute legal or license clearance.",
            },
            indent=2,
            ensure_ascii=False,
        ).encode("utf-8")

        # 6. Sanitized workflow metadata
        sanitized_meta = {
            k: v
            for k, v in workflow_metadata.items()
            if not any(pat in k.lower() for pat in _FORBIDDEN_PATTERNS)
        }
        entries["workflow_metadata.json"] = json.dumps(
            sanitized_meta, indent=2, ensure_ascii=False
        ).encode("utf-8")

        # 7. Review instructions
        entries["REVIEW_INSTRUCTIONS.md"] = (
            "# Independent ChatGPT Dataset QA Review Instructions\n\n"
            f"- **Workflow ID:** `{workflow_id}`\n"
            f"- **Dataset Name:** `{dataset_name}`\n\n"
            "Inspect `dataset.jsonl`, `schema.json`, `README.md`, `validation_report.json`, "
            "`deduplication_report.json`, `benchmark_report.json`, and "
            "`provenance_and_licensing.json`.\n\n"
            "Return a JSON document conforming to `CHATGPT_REVIEW_RESULT.schema.json` with:\n"
            "- `review_performed: true`\n"
            "- `review_package_checksum` matching the SHA-256 of `chatgpt_review_package.zip`\n"
            "- `review_status`: `approved`, `needs_revision`, or `blocked`\n"
            "- Concrete `findings`, `affected_record_ids`, and `recommended_actions`.\n\n"
            "Note: Generating or importing a result does NOT accept it; explicit operator "
            "acceptance is required, and `commercial_ready` remains `false`.\n"
        ).encode()

        # 8. Package manifest with SHA-256 & size for every file (including schema)
        file_manifest = []
        for arc_name in sorted(entries.keys()):
            _validate_member_name(arc_name)
            payload = entries[arc_name]
            file_manifest.append(
                {
                    "path": arc_name,
                    "size_bytes": len(payload),
                    "sha256": _sha256_bytes(payload),
                }
            )
        entries["package_manifest.json"] = json.dumps(
            {
                "workflow_id": workflow_id,
                "dataset_name": dataset_name,
                "created_at": created_at,
                "files": file_manifest,
            },
            indent=2,
            ensure_ascii=False,
        ).encode("utf-8")

        # 9. Persist schema alongside ZIP + build deterministic ZIP bytes
        schema_rel = self.scoped_path(
            workflow_id, self.SCHEMA_NAME, export_version=export_version
        )
        save_immutable_bytes(
            storage=storage,
            project_slug=project_slug,
            relative_path=schema_rel,
            data=review_schema_bytes,
            created_paths=created_paths,
        )

        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for arc_name in sorted(entries.keys()):
                _validate_member_name(arc_name)
                zinfo = zipfile.ZipInfo(filename=arc_name, date_time=(2026, 1, 1, 0, 0, 0))
                zinfo.compress_type = zipfile.ZIP_DEFLATED
                zf.writestr(zinfo, entries[arc_name])
        zip_bytes = buf.getvalue()
        if len(zip_bytes) > max_size_bytes:
            raise ReviewPackageError(
                f"Review package size {len(zip_bytes)} exceeds limit {max_size_bytes}"
            )

        pkg_rel = package_rel_override or self.scoped_path(
            workflow_id, self.PACKAGE_NAME, export_version=export_version
        )
        meta, _ = save_immutable_bytes(
            storage=storage,
            project_slug=project_slug,
            relative_path=pkg_rel,
            data=zip_bytes,
            created_paths=created_paths,
        )

        # 10. Reopen & verify ZIP integrity
        stored_zip = storage.read_file(project_slug, pkg_rel)
        actual_zip_sha = self._verify_zip_bytes(
            stored_zip=stored_zip,
            expected_zip_sha=meta.sha256,
            expected_jsonl_bytes=jsonl_bytes,
        )

        return ReviewPackageManifest(
            workflow_id=workflow_id,
            export_version=export_version,
            dataset_name=dataset_name,
            created_at=created_at,
            package_path=pkg_rel,
            package_sha256=actual_zip_sha,
            package_size_bytes=len(stored_zip),
            files=file_manifest,
        )

    @staticmethod
    def _verify_zip_bytes(
        *,
        stored_zip: bytes,
        expected_zip_sha: str | None = None,
        expected_jsonl_bytes: bytes | None = None,
    ) -> str:
        """Verify mandatory members, member SHA-256s, dataset content, and outer ZIP SHA-256."""
        actual_zip_sha = _sha256_bytes(stored_zip)
        if expected_zip_sha is not None and actual_zip_sha != expected_zip_sha:
            raise ReviewPackageError("Review package ZIP SHA-256 verification failed.")

        expected_mandatory = {
            "dataset.jsonl",
            "schema.json",
            "README.md",
            "validation_report.json",
            "deduplication_report.json",
            "benchmark_report.json",
            "export_manifest.json",
            "provenance_and_licensing.json",
            "deduplication_audit.json",
            "workflow_metadata.json",
            "CHATGPT_REVIEW_RESULT.schema.json",
            "REVIEW_INSTRUCTIONS.md",
            "package_manifest.json",
        }
        try:
            with zipfile.ZipFile(io.BytesIO(stored_zip), "r") as zf:
                names = set(zf.namelist())
                missing_members = expected_mandatory - names
                if missing_members:
                    raise ReviewPackageError(
                        f"Review package ZIP missing mandatory members: {sorted(missing_members)}"
                    )
                for name in names:
                    _validate_member_name(name)
                parsed_manifest = json.loads(zf.read("package_manifest.json").decode("utf-8"))
                for item in parsed_manifest["files"]:
                    member_bytes = zf.read(item["path"])
                    if _sha256_bytes(member_bytes) != item["sha256"]:
                        raise ReviewPackageError(
                            f"Checksum mismatch for member {item['path']!r} inside review ZIP"
                        )
                if (
                    expected_jsonl_bytes is not None
                    and zf.read("dataset.jsonl") != expected_jsonl_bytes
                ):
                    raise ReviewPackageError(
                        "Review ZIP dataset.jsonl does not match export records"
                    )
        except zipfile.BadZipFile as exc:
            raise ReviewPackageError(f"Corrupted review package ZIP: {exc}") from exc
        return actual_zip_sha

    def verify_existing_package(
        self,
        *,
        storage: StorageService,
        project_slug: str,
        workflow_id: str,
        export_version: int,
        records: list[dict[str, Any]],
    ) -> tuple[str, str]:
        """Reopen an existing versioned review ZIP, verify all members & return (path, sha256)."""
        pkg_rel = self.scoped_path(
            workflow_id, self.PACKAGE_NAME, export_version=export_version
        )
        stored_zip = storage.read_file(project_slug, pkg_rel)
        expected_jsonl = (
            "\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in records) + "\n"
            if records
            else ""
        ).encode("utf-8")
        sha = self._verify_zip_bytes(
            stored_zip=stored_zip,
            expected_jsonl_bytes=expected_jsonl,
        )
        return pkg_rel, sha

    def _load_history(
        self, storage: StorageService, project_slug: str, history_rel: str
    ) -> list[dict[str, Any]]:
        try:
            raw = storage.read_file(project_slug, history_rel).decode("utf-8")
            parsed = json.loads(raw)
            return parsed if isinstance(parsed, list) else []
        except Exception:
            return []

    def validate_and_import_result(
        self,
        *,
        storage: StorageService,
        project_slug: str,
        workflow_id: str,
        payload: dict[str, Any],
        package_rel: str | None = None,
    ) -> ImportedReviewEnvelope:
        """Validate review result + ZIP checksum, persist as unverified import with history."""
        try:
            result = ChatGPTReviewResult.model_validate(payload)
        except ValidationError as exc:
            raise ReviewPackageError(f"Invalid ChatGPT review result payload: {exc}") from exc

        if not result.review_performed:
            raise ReviewPackageError("Imported review result must have review_performed=true.")
        if result.workflow_id != workflow_id:
            raise ReviewPackageError(
                f"Review result workflow_id {result.workflow_id!r} does not match {workflow_id!r}."
            )

        pkg_path = package_rel or self.scoped_path(
            workflow_id, self.PACKAGE_NAME, export_version=result.export_version
        )
        if result.review_package_path is not None and result.review_package_path != pkg_path:
            raise ReviewPackageError(
                f"Review result review_package_path {result.review_package_path!r} does not "
                f"match export v{result.export_version} package {pkg_path!r}."
            )
        try:
            pkg_bytes = storage.read_file(project_slug, pkg_path)
        except Exception as exc:
            raise ReviewPackageError(
                f"Cannot import review result before {pkg_path!r} is generated."
            ) from exc

        actual_sha = _sha256_bytes(pkg_bytes)
        if result.review_package_checksum != actual_sha:
            raise ReviewPackageError(
                f"Review package checksum mismatch: expected {actual_sha}, "
                f"got {result.review_package_checksum}"
            )

        if result.review_status == "approved":
            review_state: Any = "review_result_imported_unverified"
        elif result.review_status == "needs_revision":
            review_state = "review_needs_revision"
        else:
            review_state = "review_blocked"

        envelope = ImportedReviewEnvelope(
            review_result_id=str(uuid.uuid4()),
            export_version=result.export_version,
            review_package_path=pkg_path,
            imported_at=datetime.now(timezone.utc).isoformat(),
            verified_by_operator=False,
            accepted=False,
            review_state=review_state,
            commercial_ready=False,
            release_ready=False,
            result=result,
        )

        history_rel = self.scoped_path(
            workflow_id, self.HISTORY_NAME, export_version=result.export_version
        )
        result_rel = self.scoped_path(
            workflow_id, self.RESULT_NAME, export_version=result.export_version
        )
        history = self._load_history(storage, project_slug, history_rel)
        history.append({"event_type": "imported", **envelope.model_dump(mode="json")})

        storage.save_file(
            project_slug,
            result_rel,
            json.dumps(envelope.model_dump(mode="json"), indent=2, ensure_ascii=False),
            overwrite=True,
        )
        storage.save_file(
            project_slug,
            history_rel,
            json.dumps(history, indent=2, ensure_ascii=False),
            overwrite=True,
        )
        return envelope

    def accept_review_result(
        self,
        *,
        storage: StorageService,
        project_slug: str,
        workflow_id: str,
        request: ReviewAcceptanceRequest,
    ) -> ReviewAcceptanceRecord:
        """Explicitly accept a previously imported review result with operator confirmation."""
        if not request.confirm_operator_reviewed:
            raise ReviewPackageError(
                "Explicit operator confirmation (confirm_operator_reviewed=true) is required."
            )

        history_rel = self.scoped_path(
            workflow_id, self.HISTORY_NAME, export_version=request.export_version
        )
        history = self._load_history(storage, project_slug, history_rel)
        matching_import = next(
            (
                entry
                for entry in reversed(history)
                if entry.get("event_type") == "imported"
                and entry.get("review_result_id") == request.review_result_id
                and entry.get("export_version", 1) == request.export_version
            ),
            None,
        )
        if matching_import is None:
            raise ReviewPackageError(
                f"Imported review_result_id {request.review_result_id!r} for export "
                f"v{request.export_version} not found in history."
            )

        imported_checksum = matching_import.get("result", {}).get("review_package_checksum")
        if imported_checksum != request.review_package_checksum:
            raise ReviewPackageError(
                "Acceptance review_package_checksum does not match the imported review result."
            )

        record = ReviewAcceptanceRecord(
            acceptance_id=str(uuid.uuid4()),
            export_version=request.export_version,
            review_result_id=request.review_result_id,
            review_package_checksum=request.review_package_checksum,
            operator_id=request.operator_id,
            accepted_at=datetime.now(timezone.utc).isoformat(),
            confirm_operator_reviewed=True,
            commercial_ready=False,
            release_ready=False,
        )

        history.append({"event_type": "accepted", **record.model_dump(mode="json")})
        acceptance_rel = self.scoped_path(
            workflow_id, self.ACCEPTANCE_NAME, export_version=request.export_version
        )
        storage.save_file(
            project_slug,
            acceptance_rel,
            json.dumps(record.model_dump(mode="json"), indent=2, ensure_ascii=False),
            overwrite=True,
        )
        storage.save_file(
            project_slug,
            history_rel,
            json.dumps(history, indent=2, ensure_ascii=False),
            overwrite=True,
        )
        return record
