# Dataset Export Formats

## Overview

`ExportService` (`backend/app/exporting/export_service.py`) produces immutable, versioned, workflow-scoped exports (`workflows/{workflow_id}/07_packaging/v{N}/`) with atomic writes, SHA-256 checksums, lossless round-trip verification, idempotent retries, and rollback that only deletes files created by the failed operation.

## Supported Formats

1. **JSONL (`workflows/{workflow_id}/07_packaging/v{N}/jsonl/dataset.jsonl` + optional split files):** UTF-8 newline-delimited JSON objects, verified line-by-line with `json.loads` and SHA-256.
2. **Parquet (`workflows/{workflow_id}/07_packaging/v{N}/parquet/dataset.parquet` + optional split files):** PyArrow (`pyarrow>=17.0.0,<20.0.0`) Snappy-compressed Parquet preserving nullability and logical types (`string`, `int64`, `float64`, `bool`, native `list`/`struct` for typed nested schemas, and canonical JSON encoding recorded in `adb_json_fields` Arrow schema metadata for arbitrary nested objects/extra fields). Round-trip verification reopens the file, verifies row count, column names, logical types, decodes `adb_json_fields`, compares canonical JSON values against source records, and verifies SHA-256. Raises `ParquetUnavailableError` if PyArrow is missing.
3. **Hugging Face Directory (`workflows/{workflow_id}/07_packaging/v{N}/huggingface/`):** Local dataset repository containing `README.md`, `data/*.jsonl`, `dataset_info.json`, `schema.json`, `provenance.json`, and `export_manifest.json`. Never requires HF auth or performs external uploads.

## Export Manifest & Immutability (`workflows/{workflow_id}/07_packaging/v{N}/export_manifest.json`)

- Identical retries return the existing verified export idempotently without overwriting files.
- Differing exports advance to `v{N+1}` (or raise `ExportConflictError` if a version is pinned).
- Records project/workflow IDs, `export_version`, schema ID/version, export formats, relative file paths, sizes, SHA-256 checksums, record/split counts, `encoding_metadata`, report references, `commercial_ready=false`, and `release_ready=false`.

