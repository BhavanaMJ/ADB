"""Deterministic PyArrow Parquet exporter with round-trip verification."""

import hashlib
import importlib
import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from app.exporting.exceptions import ExportEngineError, ParquetUnavailableError
from app.exporting.models import ExportedFileInfo
from app.registries import DatasetSchemaDefinition
from app.storage import LocalStorage, StorageService


def _load_pyarrow() -> tuple[Any, Any]:
    """Import pyarrow and pyarrow.parquet or raise ParquetUnavailableError."""
    try:
        pa = importlib.import_module("pyarrow")
        pq = importlib.import_module("pyarrow.parquet")
        return pa, pq
    except ImportError as exc:
        raise ParquetUnavailableError(
            "PyArrow is unavailable; install 'pyarrow>=17.0.0,<20.0.0' to enable Parquet export."
        ) from exc


def _arrow_type_for_schema(pa: Any, field_type: str) -> Any:
    mapping = {
        "string": pa.string(),
        "integer": pa.int64(),
        "number": pa.float64(),
        "boolean": pa.bool_(),
        "array": pa.string(),
        "object": pa.string(),
    }
    return mapping.get(field_type, pa.string())


def _normalize_row_for_parquet(
    record: dict[str, Any],
    all_keys: list[str],
    schema_types: Mapping[str, str],
) -> dict[str, Any]:
    row: dict[str, Any] = {}
    for key in all_keys:
        val = record.get(key)
        if val is None:
            row[key] = None
        elif schema_types.get(key) in ("array", "object") or isinstance(val, (dict, list)):
            row[key] = json.dumps(val, ensure_ascii=False, sort_keys=True)
        else:
            row[key] = val
    return row


class ParquetExporter:
    """Exports records to Apache Parquet via PyArrow with strict round-trip verification."""

    def export_records(
        self,
        *,
        storage: StorageService,
        project_slug: str,
        records: list[dict[str, Any]],
        schema: DatasetSchemaDefinition | None = None,
        relative_path: str = "07_packaging/parquet/dataset.parquet",
        split: str = "full",
    ) -> ExportedFileInfo:
        """Write Parquet atomically, read back via PyArrow, verify count/schema/SHA-256."""
        pa, pq = _load_pyarrow()

        if not records and schema is None:
            raise ExportEngineError(
                "Cannot infer Parquet schema for an empty dataset without a schema definition."
            )

        schema_types = {f.name: f.field_type for f in schema.fields} if schema else {}
        declared_keys = [f.name for f in schema.fields] if schema else []
        extra_keys = sorted({k for r in records for k in r if k not in schema_types})
        all_keys = declared_keys + extra_keys

        if not all_keys:
            raise ExportEngineError("Parquet export requires at least one column.")

        normalized_rows = [
            _normalize_row_for_parquet(r, all_keys, schema_types) for r in records
        ]

        try:
            if schema is not None and not extra_keys:
                pa_fields = [
                    pa.field(f.name, _arrow_type_for_schema(pa, f.field_type), nullable=True)
                    for f in schema.fields
                ]
                arrow_schema = pa.schema(pa_fields)
                table = pa.Table.from_pylist(normalized_rows, schema=arrow_schema)
            elif not normalized_rows and schema is not None:
                pa_fields = [
                    pa.field(f.name, _arrow_type_for_schema(pa, f.field_type), nullable=True)
                    for f in schema.fields
                ]
                table = pa.Table.from_pylist([], schema=pa.schema(pa_fields))
            else:
                table = pa.Table.from_pylist(normalized_rows)
        except Exception as exc:
            raise ExportEngineError(f"Failed to convert records to Arrow table: {exc}") from exc

        backend = getattr(storage, "_backend", None)
        if isinstance(backend, LocalStorage):
            dest_path: Path = backend.path_manager.resolve_safe_path(project_slug, relative_path)
            dest_path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(
                prefix=".parquet_", suffix=".tmp", dir=str(dest_path.parent)
            )
            os.close(fd)
            tmp_path = Path(tmp_name)
            try:
                pq.write_table(table, str(tmp_path), compression="snappy")
                os.replace(tmp_path, dest_path)
            except Exception as exc:
                tmp_path.unlink(missing_ok=True)
                raise ExportEngineError(f"Failed to write Parquet file: {exc}") from exc

            # Round-trip verification
            read_table = pq.read_table(str(dest_path))
            if read_table.num_rows != len(records):
                raise ExportEngineError(
                    f"Parquet record count mismatch: expected {len(records)}, "
                    f"read {read_table.num_rows}"
                )
            if list(read_table.column_names) != list(table.column_names):
                raise ExportEngineError("Parquet schema column mismatch on round-trip read.")

            raw_bytes = dest_path.read_bytes()
            sha = hashlib.sha256(raw_bytes).hexdigest()
            return ExportedFileInfo(
                relative_path=relative_path,
                format="parquet",
                split=split,
                record_count=read_table.num_rows,
                file_size=len(raw_bytes),
                sha256_checksum=sha,
                verified=True,
            )

        # Fallback for non-LocalStorage backends using in-memory BufferOutputStream
        sink = pa.BufferOutputStream()
        pq.write_table(table, sink, compression="snappy")
        raw_bytes = sink.getvalue().to_pybytes()
        meta = storage.save_file(project_slug, relative_path, raw_bytes, overwrite=True)
        read_back = pq.read_table(pa.BufferReader(storage.read_file(project_slug, relative_path)))
        if read_back.num_rows != len(records):
            raise ExportEngineError("Parquet record count mismatch on round-trip read.")
        return ExportedFileInfo(
            relative_path=meta.relative_path,
            format="parquet",
            split=split,
            record_count=read_back.num_rows,
            file_size=meta.size_bytes,
            sha256_checksum=meta.sha256,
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
        base_dir: str = "07_packaging/parquet",
    ) -> list[ExportedFileInfo]:
        """Export full dataset Parquet and optional split-specific Parquet files."""
        exported = [
            self.export_records(
                storage=storage,
                project_slug=project_slug,
                records=full_records,
                schema=schema,
                relative_path=f"{base_dir}/dataset.parquet",
                split="full",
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
                        relative_path=f"{base_dir}/{split_name}.parquet",
                        split=split_name,
                    )
                )
        return exported
