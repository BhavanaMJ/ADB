"""Deterministic PyArrow Parquet exporter with lossless value round-trip verification."""

import hashlib
import importlib
import json
import math
from collections.abc import Mapping
from typing import Any

from app.exporting._immutable import save_immutable_bytes
from app.exporting.exceptions import ExportEngineError, ParquetUnavailableError
from app.exporting.models import ExportedFileInfo
from app.registries import DatasetSchemaDefinition, SchemaFieldSpec
from app.storage import StorageService

_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1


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


def _canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _arrow_type_for_spec(pa: Any, spec: SchemaFieldSpec) -> tuple[Any, bool]:
    """Return (Arrow DataType, uses_json_encoding) for a SchemaFieldSpec."""
    if spec.field_type == "string":
        return pa.string(), False
    if spec.field_type == "integer":
        return pa.int64(), False
    if spec.field_type == "number":
        return pa.float64(), False
    if spec.field_type == "boolean":
        return pa.bool_(), False
    if spec.field_type == "array" and spec.items is not None:
        item_type, item_is_json = _arrow_type_for_spec(pa, spec.items)
        if not item_is_json:
            return pa.list_(pa.field("item", item_type, nullable=True)), False
    if spec.field_type == "object" and spec.properties:
        child_fields = []
        any_json = False
        for prop_name, prop_spec in sorted(spec.properties.items()):
            child_type, child_json = _arrow_type_for_spec(pa, prop_spec)
            if child_json:
                any_json = True
                break
            child_fields.append(pa.field(prop_name, child_type, nullable=True))
        if not any_json and child_fields:
            return pa.struct(child_fields), False
    return pa.string(), True


def _infer_extra_field_spec(records: list[dict[str, Any]], key: str) -> tuple[str, bool]:
    """Infer logical type and whether JSON encoding is needed for an undeclared extra field."""
    non_null = [r[key] for r in records if key in r and r[key] is not None]
    if not non_null:
        return "string", False
    if all(isinstance(v, bool) for v in non_null):
        return "boolean", False
    if all(isinstance(v, int) and not isinstance(v, bool) for v in non_null):
        return "integer", False
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in non_null):
        return "number", False
    if all(isinstance(v, str) for v in non_null):
        return "string", False
    return "json", True


def _verify_logical_arrow_type(pa: Any, arrow_type: Any, logical_type: str) -> bool:
    if logical_type == "string":
        return bool(pa.types.is_string(arrow_type) or pa.types.is_large_string(arrow_type))
    if logical_type == "integer":
        return bool(pa.types.is_integer(arrow_type))
    if logical_type == "number":
        return bool(pa.types.is_floating(arrow_type))
    if logical_type == "boolean":
        return bool(pa.types.is_boolean(arrow_type))
    if logical_type == "array":
        return bool(pa.types.is_list(arrow_type) or pa.types.is_large_list(arrow_type))
    if logical_type == "object":
        return bool(pa.types.is_struct(arrow_type))
    return True


def _validate_numeric_representability(
    val: Any, logical_type: str, key: str
) -> None:
    """Reject values that cannot be represented losslessly by the selected Arrow numeric type."""
    if val is None:
        return
    if logical_type == "integer":
        if isinstance(val, bool) or not isinstance(val, int):
            raise ExportEngineError(
                f"Field {key!r} declared as integer cannot encode {type(val).__name__} ({val!r})."
            )
        if val < _INT64_MIN or val > _INT64_MAX:
            raise ExportEngineError(
                f"Integer value {val} in field {key!r} exceeds lossless int64 bounds."
            )
    elif logical_type == "number":
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ExportEngineError(
                f"Field {key!r} declared as number cannot encode {type(val).__name__} ({val!r})."
            )
        fval = float(val)
        if not math.isfinite(fval):
            raise ExportEngineError(f"Non-finite numeric value {val!r} in field {key!r}.")
        if isinstance(val, int) and int(fval) != val:
            raise ExportEngineError(
                f"Integer value {val} in number field {key!r} loses precision in float64."
            )


def _values_logically_equal(expected: Any, actual: Any, logical_type: str) -> bool:
    """Compare expected vs reconstructed value with strict bool/int/number semantics."""
    if expected is None or actual is None:
        return expected is None and actual is None
    if logical_type == "boolean":
        return isinstance(expected, bool) and isinstance(actual, bool) and expected is actual
    if logical_type == "integer":
        return (
            not isinstance(expected, bool)
            and not isinstance(actual, bool)
            and isinstance(expected, int)
            and isinstance(actual, int)
            and expected == actual
        )
    if logical_type == "number":
        if isinstance(expected, bool) or isinstance(actual, bool):
            return False
        if not isinstance(expected, (int, float)) or not isinstance(actual, (int, float)):
            return False
        return float(expected) == float(actual)
    return _canonical_json(expected) == _canonical_json(actual)


def _normalize_row(
    record: dict[str, Any],
    all_keys: list[str],
    json_encoded_fields: set[str],
    logical_types: Mapping[str, str],
) -> dict[str, Any]:
    row: dict[str, Any] = {}
    for key in all_keys:
        val = record.get(key)
        if val is None:
            row[key] = None
        elif key in json_encoded_fields:
            row[key] = _canonical_json(val)
        else:
            _validate_numeric_representability(val, logical_types[key], key)
            row[key] = val
    return row


class ParquetExporter:
    """Exports records to Apache Parquet with immutable writes and lossless verification."""

    def export_records(
        self,
        *,
        storage: StorageService,
        project_slug: str,
        records: list[dict[str, Any]],
        schema: DatasetSchemaDefinition | None = None,
        relative_path: str = "07_packaging/parquet/dataset.parquet",
        split: str = "full",
        created_paths: list[str] | None = None,
    ) -> ExportedFileInfo:
        """Write Parquet immutably, reopen, verify count/types/values/SHA-256."""
        pa, pq = _load_pyarrow()

        if not records and schema is None:
            raise ExportEngineError(
                "Cannot infer Parquet schema for an empty dataset without a schema definition."
            )

        spec_map: Mapping[str, SchemaFieldSpec] = (
            {f.name: f for f in schema.fields} if schema else {}
        )
        declared_keys = [f.name for f in schema.fields] if schema else []
        extra_keys = sorted({k for r in records for k in r if k not in spec_map})
        all_keys = declared_keys + extra_keys
        if not all_keys:
            raise ExportEngineError("Parquet export requires at least one column.")

        pa_fields = []
        logical_types: dict[str, str] = {}
        json_encoded_fields: set[str] = set()

        for key in declared_keys:
            spec = spec_map[key]
            arrow_type, uses_json = _arrow_type_for_spec(pa, spec)
            pa_fields.append(pa.field(key, arrow_type, nullable=True))
            if uses_json:
                json_encoded_fields.add(key)
                logical_types[key] = "string"
            else:
                logical_types[key] = spec.field_type

        for key in extra_keys:
            inferred_type, uses_json = _infer_extra_field_spec(records, key)
            if uses_json:
                pa_fields.append(pa.field(key, pa.string(), nullable=True))
                json_encoded_fields.add(key)
                logical_types[key] = "string"
            else:
                arrow_type, _ = _arrow_type_for_spec(
                    pa, SchemaFieldSpec(name=key, field_type=inferred_type)  # type: ignore[arg-type]
                )
                pa_fields.append(pa.field(key, arrow_type, nullable=True))
                logical_types[key] = inferred_type

        schema_metadata = {
            b"adb_json_fields": json.dumps(sorted(json_encoded_fields)).encode("utf-8"),
            b"adb_logical_types": json.dumps(logical_types, sort_keys=True).encode("utf-8"),
        }
        arrow_schema = pa.schema(pa_fields, metadata=schema_metadata)

        normalized_rows = [
            _normalize_row(r, all_keys, json_encoded_fields, logical_types) for r in records
        ]
        try:
            table = pa.Table.from_pylist(normalized_rows, schema=arrow_schema)
        except Exception as exc:
            raise ExportEngineError(f"Failed to convert records to Arrow table: {exc}") from exc

        sink = pa.BufferOutputStream()
        pq.write_table(table, sink, compression="snappy")
        raw_bytes = sink.getvalue().to_pybytes()

        meta, _ = save_immutable_bytes(
            storage=storage,
            project_slug=project_slug,
            relative_path=relative_path,
            data=raw_bytes,
            created_paths=created_paths,
        )

        # Full round-trip verification: reopen, verify count, columns, logical types, values & SHA
        stored_bytes = storage.read_file(project_slug, relative_path)
        actual_sha = hashlib.sha256(stored_bytes).hexdigest()
        if actual_sha != meta.sha256:
            raise ExportEngineError(f"Parquet SHA-256 mismatch for {relative_path}")

        read_table = pq.read_table(pa.BufferReader(stored_bytes))
        if read_table.num_rows != len(records):
            raise ExportEngineError(
                f"Parquet record count mismatch: expected {len(records)}, "
                f"read {read_table.num_rows}"
            )
        if list(read_table.column_names) != all_keys:
            raise ExportEngineError("Parquet schema column mismatch on round-trip read.")

        for key in all_keys:
            field = read_table.schema.field(key)
            if not _verify_logical_arrow_type(pa, field.type, logical_types[key]):
                raise ExportEngineError(
                    f"Parquet logical type mismatch for {key!r}: "
                    f"expected {logical_types[key]}, got {field.type}"
                )

        raw_meta = read_table.schema.metadata or {}
        encoded_cols = set(json.loads(raw_meta.get(b"adb_json_fields", b"[]").decode("utf-8")))
        reconstructed_raw = read_table.to_pylist()
        for idx, (orig, row) in enumerate(zip(records, reconstructed_raw, strict=True)):
            for key in all_keys:
                expected_val = orig.get(key)
                actual_val = row.get(key)
                if actual_val is not None and key in encoded_cols:
                    actual_val = json.loads(actual_val)
                comp_type = "json" if key in encoded_cols else logical_types[key]
                if not _values_logically_equal(expected_val, actual_val, comp_type):
                    raise ExportEngineError(
                        f"Parquet round-trip value mismatch at row {idx} field {key!r}: "
                        f"expected={expected_val!r}, actual={actual_val!r}"
                    )

        return ExportedFileInfo(
            relative_path=meta.relative_path,
            format="parquet",
            split=split,
            record_count=read_table.num_rows,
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
        base_dir: str = "07_packaging/parquet",
        created_paths: list[str] | None = None,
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
                        schema=schema,
                        relative_path=f"{base_dir}/{split_name}.parquet",
                        split=split_name,
                        created_paths=created_paths,
                    )
                )
        return exported
