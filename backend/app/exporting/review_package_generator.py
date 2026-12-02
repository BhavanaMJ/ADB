"""ChatGPT independent QA review package generator and result importer."""

import hashlib
import json
import os
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from pydantic import ValidationError

from app.exporting.exceptions import ReviewPackageError
from app.exporting.models import ChatGPTReviewResult, ReviewPackageManifest
from app.registries import DatasetSchemaDefinition
from app.storage import LocalStorage, StorageService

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


def safe_extract_zip(zip_path: Path, dest_dir: Path) -> list[Path]:
    """Safely extract a ZIP archive into dest_dir while blocking traversal members."""
    resolved_dest = dest_dir.resolve()
    resolved_dest.mkdir(parents=True, exist_ok=True)
    extracted: list[Path] = []
    with zipfile.ZipFile(zip_path, "r") as zf:
        for info in zf.infolist():
            member = info.filename
            if member.startswith("/") or "\\" in member or ".." in PurePosixPath(member).parts:
                raise ReviewPackageError(f"Blocked unsafe ZIP member during extraction: {member!r}")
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
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(info.filename))
            extracted.append(target)
    return extracted


class ReviewPackageGenerator:
    """Generates self-contained ChatGPT QA review ZIPs and validates imported results."""

    PACKAGE_PATH = "08_chatgpt_review/chatgpt_review_package.zip"
    SCHEMA_PATH = "08_chatgpt_review/CHATGPT_REVIEW_RESULT.schema.json"
    RESULT_PATH = "08_chatgpt_review/CHATGPT_REVIEW_RESULT.json"
    HISTORY_PATH = "08_chatgpt_review/review_history.json"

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
        max_size_bytes: int = 100 * 1024 * 1024,
    ) -> ReviewPackageManifest:
        """Assemble chatgpt_review_package.zip + CHATGPT_REVIEW_RESULT.schema.json."""
        created_at = datetime.now(timezone.utc).isoformat()
        entries: dict[str, bytes] = {}

        # 1. Actual candidate dataset JSONL
        jsonl_bytes = (
            "\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in records) + "\n"
            if records
            else ""
        ).encode("utf-8")
        entries["dataset.jsonl"] = jsonl_bytes

        # 2. Schema definition & dataset card & export manifest
        entries["schema.json"] = json.dumps(
            schema.model_dump(mode="json"), indent=2, ensure_ascii=False
        ).encode("utf-8")
        entries["README.md"] = dataset_card_markdown.encode("utf-8")
        entries["export_manifest.json"] = json.dumps(
            export_manifest_payload, indent=2, ensure_ascii=False
        ).encode("utf-8")

        # 3. Existing workspace reports (if present)
        optional_workspace_files = {
            "validation_report.json": "04_quality/validation_report.json",
            "deduplication_report.json": "04_quality/deduplication_report.json",
            "benchmark_report.json": "05_benchmark/benchmark_report.json",
            "deduplication_audit.json": "06_audit/deduplication_audit.json",
            "duplicate_records.jsonl": "03_generation/rejected/duplicate_records.jsonl",
        }
        for arc_name, rel_path in optional_workspace_files.items():
            try:
                entries[arc_name] = storage.read_file(project_slug, rel_path)
            except Exception:
                entries[arc_name] = json.dumps(
                    {"status": "not_generated", "source_path": rel_path}, indent=2
                ).encode("utf-8")

        # 4. Provenance & licensing evidence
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

        # 5. Sanitized workflow & generation metadata (never include secrets/keys)
        sanitized_meta = {
            k: v
            for k, v in workflow_metadata.items()
            if not any(pat in k.lower() for pat in _FORBIDDEN_PATTERNS)
        }
        entries["workflow_metadata.json"] = json.dumps(
            sanitized_meta, indent=2, ensure_ascii=False
        ).encode("utf-8")

        # 6. Review instructions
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
            "Note: Generating this package does NOT approve the dataset, and approval does NOT "
            "grant commercial or legal clearance (`commercial_ready` remains `false`).\n"
        ).encode()

        # 7. Package manifest with SHA-256 of each included file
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

        # Write ZIP atomically
        backend = getattr(storage, "_backend", None)
        if isinstance(backend, LocalStorage):
            zip_dest = backend.path_manager.resolve_safe_path(project_slug, self.PACKAGE_PATH)
            zip_dest.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=".review_pkg_", suffix=".tmp", dir=str(zip_dest.parent)
            )
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                    for arc_name in sorted(entries.keys()):
                        _validate_member_name(arc_name)
                        zf.writestr(arc_name, entries[arc_name])
                zip_bytes = tmp_path.read_bytes()
                if len(zip_bytes) > max_size_bytes:
                    raise ReviewPackageError(
                        f"Review package size {len(zip_bytes)} exceeds limit {max_size_bytes}"
                    )
                os.replace(tmp_path, zip_dest)
            except Exception as exc:
                tmp_path.unlink(missing_ok=True)
                if isinstance(exc, ReviewPackageError):
                    raise
                raise ReviewPackageError(f"Failed to create review package ZIP: {exc}") from exc
            pkg_sha = _sha256_bytes(zip_bytes)
            pkg_size = len(zip_bytes)
        else:
            import io

            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for arc_name in sorted(entries.keys()):
                    _validate_member_name(arc_name)
                    zf.writestr(arc_name, entries[arc_name])
            zip_bytes = buf.getvalue()
            if len(zip_bytes) > max_size_bytes:
                raise ReviewPackageError(
                    f"Review package size {len(zip_bytes)} exceeds limit {max_size_bytes}"
                )
            meta = storage.save_file(project_slug, self.PACKAGE_PATH, zip_bytes, overwrite=True)
            pkg_sha = meta.sha256
            pkg_size = meta.size_bytes

        # 8. Write CHATGPT_REVIEW_RESULT.schema.json
        schema_json = json.dumps(
            ChatGPTReviewResult.model_json_schema(), indent=2, ensure_ascii=False
        )
        storage.save_file(project_slug, self.SCHEMA_PATH, schema_json, overwrite=True)

        return ReviewPackageManifest(
            workflow_id=workflow_id,
            dataset_name=dataset_name,
            created_at=created_at,
            package_path=self.PACKAGE_PATH,
            package_sha256=pkg_sha,
            package_size_bytes=pkg_size,
            files=file_manifest,
        )

    def validate_and_import_result(
        self,
        *,
        storage: StorageService,
        project_slug: str,
        workflow_id: str,
        payload: dict[str, Any],
    ) -> ChatGPTReviewResult:
        """Validate review result schema + exact ZIP checksum and persist with history."""
        try:
            result = ChatGPTReviewResult.model_validate(payload)
        except ValidationError as exc:
            raise ReviewPackageError(f"Invalid ChatGPT review result payload: {exc}") from exc

        if not result.review_performed:
            raise ReviewPackageError(
                "Imported review result must have review_performed=true."
            )
        if result.workflow_id != workflow_id:
            raise ReviewPackageError(
                f"Review result workflow_id {result.workflow_id!r} does not match {workflow_id!r}."
            )

        try:
            pkg_bytes = storage.read_file(project_slug, self.PACKAGE_PATH)
        except Exception as exc:
            raise ReviewPackageError(
                "Cannot import review result before chatgpt_review_package.zip is generated."
            ) from exc

        actual_sha = _sha256_bytes(pkg_bytes)
        if result.review_package_checksum != actual_sha:
            raise ReviewPackageError(
                f"Review package checksum mismatch: expected {actual_sha}, "
                f"got {result.review_package_checksum}"
            )

        # Load and preserve existing review history
        history: list[dict[str, Any]] = []
        try:
            existing_raw = storage.read_file(project_slug, self.HISTORY_PATH).decode("utf-8")
            parsed_history = json.loads(existing_raw)
            if isinstance(parsed_history, list):
                history = parsed_history
        except Exception:
            history = []

        imported_entry = {
            "imported_at": datetime.now(timezone.utc).isoformat(),
            "commercial_ready": False,
            "result": result.model_dump(mode="json"),
        }
        history.append(imported_entry)

        storage.save_file(
            project_slug,
            self.RESULT_PATH,
            json.dumps(result.model_dump(mode="json"), indent=2, ensure_ascii=False),
            overwrite=True,
        )
        storage.save_file(
            project_slug,
            self.HISTORY_PATH,
            json.dumps(history, indent=2, ensure_ascii=False),
            overwrite=True,
        )
        return result
