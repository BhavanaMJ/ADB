"""Deterministic UTF-8 JSONL exporter with immutable writes and round-trip verification."""

import hashlib
import json
from typing import Any

from app.exporting._immutable import save_immutable_bytes
from app.exporting.exceptions import ExportEngineError
from app.exporting.models import ExportedFileInfo
from app.storage import StorageService


class JsonlExporter:
    """Exports records to UTF-8 JSONL and verifies every line on read-back."""

    def export_records(
        self,
        *,
        storage: StorageService,
        project_slug: str,
        records: list[dict[str, Any]],
        relative_path: str = "07_packaging/jsonl/dataset.jsonl",
        split: str = "full",
        created_paths: list[str] | None = None,
    ) -> ExportedFileInfo:
        """Write records as UTF-8 JSONL immutably, re-read, and verify every line and SHA-256."""
        lines: list[str] = []
        for idx, record in enumerate(records):
            if not isinstance(record, dict):
                raise ExportEngineError(
                    f"JSONL export requires dict records; got {type(record).__name__} at {idx}"
                )
            try:
                lines.append(
                    json.dumps(record, ensure_ascii=False, sort_keys=True, allow_nan=False)
                )
            except (TypeError, ValueError) as exc:
                raise ExportEngineError(
                    f"Record {idx} contains non-JSON-serializable values: {exc}"
                ) from exc

        payload = ("\n".join(lines) + "\n") if lines else ""
        meta, _ = save_immutable_bytes(
            storage=storage,
            project_slug=project_slug,
            relative_path=relative_path,
            data=payload.encode("utf-8"),
            created_paths=created_paths,
        )

        # Round-trip verification
        raw_bytes = storage.read_file(project_slug, relative_path)
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if actual_sha != meta.sha256:
            raise ExportEngineError(f"SHA-256 mismatch on JSONL verification for {relative_path}")

        decoded_lines = [
            line for line in raw_bytes.decode("utf-8").splitlines() if line.strip()
        ]
        if len(decoded_lines) != len(records):
            raise ExportEngineError(
                f"JSONL record count mismatch for {relative_path}: "
                f"expected {len(records)}, read {len(decoded_lines)}"
            )
        for line_no, line in enumerate(decoded_lines, start=1):
            parsed = json.loads(line)
            if not isinstance(parsed, dict):
                raise ExportEngineError(
                    f"JSONL line {line_no} in {relative_path} did not parse as a JSON object"
                )

        return ExportedFileInfo(
            relative_path=meta.relative_path,
            format="jsonl",
            split=split,
            record_count=len(records),
            file_size=meta.size_bytes,
            sha256_checksum=actual_sha,
            verified=True,
        )

    def export_with_splits(
        self,
        *,
        storage: StorageService,
        project_slug: str,
        full_records: list[dict[str, Any]],
        splits: dict[str, list[dict[str, Any]]] | None = None,
        base_dir: str = "07_packaging/jsonl",
        created_paths: list[str] | None = None,
    ) -> list[ExportedFileInfo]:
        """Export full dataset JSONL and optional split-specific JSONL files."""
        exported = [
            self.export_records(
                storage=storage,
                project_slug=project_slug,
                records=full_records,
                relative_path=f"{base_dir}/dataset.jsonl",
                split="full",
                created_paths=created_paths,
            )
        ]
        if splits:
            for split_name, split_rows in sorted(splits.items()):
                if split_name == "full":
                    continue
                exported.append(
                    self.export_records(
                        storage=storage,
                        project_slug=project_slug,
                        records=split_rows,
                        relative_path=f"{base_dir}/{split_name}.jsonl",
                        split=split_name,
                        created_paths=created_paths,
                    )
                )
        return exported
