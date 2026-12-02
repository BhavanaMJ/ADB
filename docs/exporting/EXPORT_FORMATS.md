# Dataset Export Formats

## Overview

`ExportService` (`backend/app/exporting/export_service.py`) produces verified, local-first exports with atomic writes, SHA-256 checksums, round-trip verification, and automatic partial-failure cleanup.

## Supported Formats

1. **JSONL (`07_packaging/jsonl/dataset.jsonl` + optional split files):** UTF-8 newline-delimited JSON objects, verified line-by-line with `json.loads` and SHA-256.
2. **Parquet (`07_packaging/parquet/dataset.parquet` + optional split files):** PyArrow (`pyarrow>=17.0.0,<20.0.0`) Snappy-compressed Parquet with explicit nullable schema handling and round-trip `pq.read_table` count/schema verification. Raises `ParquetUnavailableError` if PyArrow is missing (never silently falls back).
3. **Hugging Face Directory (`07_packaging/huggingface/`):** Local dataset repository containing `README.md`, `data/*.jsonl`, `dataset_info.json`, `schema.json`, `provenance.json`, and `export_manifest.json`. Never requires HF auth or performs external uploads.

## Export Manifest (`07_packaging/export_manifest.json`)

Records project/workflow IDs, schema ID/version, export formats, relative file paths, sizes, SHA-256 checksums, record/split counts, report references, `commercial_ready=false`, and `release_ready=false`.
