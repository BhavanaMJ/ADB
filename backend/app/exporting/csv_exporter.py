"""Deterministic UTF-8 CSV exporter with immutable writes and round-trip verification."""

import csv
import hashlib
import io
import json
import re
from typing import Any

from app.exporting._immutable import save_immutable_bytes
from app.exporting.exceptions import ExportEngineError
from app.exporting.models import ExportedFileInfo
from app.registries import DatasetSchemaDefinition
from app.storage import StorageService

_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")
_PURE_NUMERIC_RE = re.compile(r"^-?\d+(?:\.\d+)?$")


def _resolve_columns(
    records: list[dict[str, Any]],
    schema: DatasetSchemaDefinition | None = None,
) -> list[str]:
    """Resolve deterministic column ordering from schema fields plus any sorted extra keys."""
    columns: list[str] = [f.name for f in schema.fields] if schema is not None else []
    seen = set(columns)
    extra: set[str] = set()
    for record in records:
        if isinstance(record, dict):
            for key in record:
                if key not in seen:
                    extra.add(str(key))
    columns.extend(sorted(extra))
    return columns


def _sanitize_csv_cell(value: Any, *, protect_formula_injection: bool) -> str:
    """Serialize a record field to a deterministic CSV cell string."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return str(value)
    if isinstance(value, (dict, list)):
        text = json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
    else:
        text = str(value)
    if (
        protect_formula_injection
        and text
        and text[0] in _FORMULA_PREFIXES
        and not _PURE_NUMERIC_RE.fullmatch(text)
    ):
        return f"'{text}"
    return text


class CsvExporter:
    """Exports records to UTF-8 CSV with deterministic column order and round-trip checks."""

    def export_records(
        self,
        *,
        storage: StorageService,
        project_slug: str,
        records: list[dict[str, Any]],
        schema: DatasetSchemaDefinition | None = None,
        relative_path: str = "07_packaging/csv/dataset.csv",
        split: str = "full",
        created_paths: list[str] | None = None,
        protect_formula_injection: bool = True,
    ) -> ExportedFileInfo:
        """Write records as UTF-8 CSV immutably, re-read, and verify row count and SHA-256."""
        for idx, record in enumerate(records):
            if not isinstance(record, dict):
                raise ExportEngineError(
                    f"CSV export requires dict records; got {type(record).__name__} at {idx}"
                )

        columns = _resolve_columns(records, schema)
        expected_rows: list[dict[str, str]] = []
        buf = io.StringIO()
        if columns:
            writer = csv.DictWriter(
                buf,
                fieldnames=columns,
                extrasaction="ignore",
                lineterminator="\n",
                quoting=csv.QUOTE_MINIMAL,
            )
            writer.writeheader()
            for record in records:
                row = {
                    col: _sanitize_csv_cell(
                        record.get(col),
                        protect_formula_injection=protect_formula_injection,
                    )
                    for col in columns
                }
                expected_rows.append(row)
                writer.writerow(row)

        payload_bytes = buf.getvalue().encode("utf-8")
        meta, _ = save_immutable_bytes(
            storage=storage,
            project_slug=project_slug,
            relative_path=relative_path,
            data=payload_bytes,
            created_paths=created_paths,
        )

        raw_bytes = storage.read_file(project_slug, relative_path)
        actual_sha = hashlib.sha256(raw_bytes).hexdigest()
        if actual_sha != meta.sha256:
            raise ExportEngineError(f"SHA-256 mismatch on CSV verification for {relative_path}")

        decoded = raw_bytes.decode("utf-8")
        if columns:
            reader = csv.DictReader(io.StringIO(decoded))
            parsed_rows = list(reader)
            if list(reader.fieldnames or []) != columns:
                raise ExportEngineError(
                    f"CSV header mismatch for {relative_path}: "
                    f"expected {columns}, read {reader.fieldnames}"
                )
            if len(parsed_rows) != len(expected_rows):
                raise ExportEngineError(
                    f"CSV record count mismatch for {relative_path}: "
                    f"expected {len(expected_rows)}, read {len(parsed_rows)}"
                )
            col_set = set(columns)
            for row_idx, (expected_row, parsed_row) in enumerate(
                zip(expected_rows, parsed_rows, strict=True)
            ):
                if set(parsed_row.keys()) != col_set:
                    raise ExportEngineError(
                        f"CSV column structure mismatch in {relative_path} at row {row_idx}: "
                        f"expected {columns}, read {list(parsed_row.keys())}"
                    )
                for col in columns:
                    if parsed_row.get(col) != expected_row[col]:
                        raise ExportEngineError(
                            f"CSV round-trip value mismatch in {relative_path} at row {row_idx}, "
                            f"column {col!r}: expected {expected_row[col]!r}, "
                            f"read {parsed_row.get(col)!r}"
                        )

        return ExportedFileInfo(
            relative_path=meta.relative_path,
            format="csv",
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
        schema: DatasetSchemaDefinition | None = None,
        splits: dict[str, list[dict[str, Any]]] | None = None,
        base_dir: str = "07_packaging/csv",
        created_paths: list[str] | None = None,
        protect_formula_injection: bool = True,
    ) -> list[ExportedFileInfo]:
        """Export full dataset CSV and optional split-specific CSV files."""
        exported = [
            self.export_records(
                storage=storage,
                project_slug=project_slug,
                records=full_records,
                schema=schema,
                relative_path=f"{base_dir}/dataset.csv",
                split="full",
                created_paths=created_paths,
                protect_formula_injection=protect_formula_injection,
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
                        schema=schema,
                        relative_path=f"{base_dir}/{split_name}.csv",
                        split=split_name,
                        created_paths=created_paths,
                        protect_formula_injection=protect_formula_injection,
                    )
                )
        return exported
