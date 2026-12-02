# Dataset Export Formats

## Overview

`ExportService` (`backend/app/exporting/export_service.py`) produces immutable, versioned, workflow-scoped exports (`workflows/{workflow_id}/07_packaging/v{N}/`) with atomic writes, SHA-256 checksums, lossless round-trip verification, idempotent retries, and rollback that only deletes files created by the failed operation.

## Supported Formats

1. **JSONL (`workflows/{workflow_id}/07_packaging/v{N}/jsonl/dataset.jsonl` + optional split files):** UTF-8 newline-delimited JSON objects, verified line-by-line with `json.loads` and SHA-256.
2. **Parquet (`workflows/{workflow_id}/07_packaging/v{N}/parquet/dataset.parquet` + optional split files):** PyArrow (`pyarrow>=17.0.0,<20.0.0`) Snappy-compressed Parquet preserving nullability and logical types (`string`, `int64`, `float64`, `bool`, native `list`/`struct` for typed nested schemas, and canonical JSON encoding recorded in `adb_json_fields` Arrow schema metadata for arbitrary nested objects/extra fields). Numeric policy: `integer` enforces lossless `int64` bounds; `number` enforces finite `float64` without integer precision loss and keeps `bool` distinct from `int`/`number`. Round-trip verification reopens the file, verifies row count, column names, logical types, decodes `adb_json_fields`, compares values against source records, and verifies SHA-256. Raises `ParquetUnavailableError` if PyArrow is missing.
3. **Hugging Face Directory (`workflows/{workflow_id}/07_packaging/v{N}/huggingface/`):** Local dataset repository containing `README.md`, `data/*.jsonl`, `dataset_info.json`, `schema.json`, `provenance.json`, and `export_manifest.json`. Never requires HF auth or performs external uploads.

## Export Specification Digest, Reservations & Immutability

- **Full Specification Digest:** Computed over records, full schema definition/version, dataset name/type/version/description, formats, split names/records, validation/dedup/benchmark/split/provenance summaries, configured sources, and `exporter_version` (excluding volatile timestamps).
- **Concurrency-Safe Version Reservation & Crash-Recoverable Locking:**
  - `atomic_version_lock()` (`backend/app/exporting/_immutable.py`) writes an owner-tokenized JSON lock (`.v{N}.lease.lock` with `owner`, `pid`, `created_at`, conservative `expires_at` = `30.0s` default) atomically via `os.link`. Stale locks from crashed processes are recovered through `.recovering`, and stale `.recovering` locks are themselves transitioned exclusively via a per-stale-identity `.takeover.<hash>` `os.link` guard that re-inspects `.recovering` before `os.replace`. Live locks are never reclaimed, lock cleanup verifies `owner` before unlinking, and unrecoverable states fail closed with an actionable `ExportEngineError`.
  - `.v{N}.reservation` uses an owner token and background lease renewal (`_ReservationRenewer`). `_ReservationRenewer` records renewal errors/ownership loss in thread-safe state and raises `ExportEngineError` from `check_health()`. `ExportService` verifies lease health and on-disk reservation ownership after `after_reserve_hook`, between major format stages, before writing `export_manifest.json`, before generating the review package, and before returning. `_ReservationRenewer.stop()` guarantees thread termination before cleanup or reservation release; if the renewer thread remains alive after timeout, `stop()` raises `ExportEngineError` and `ExportService` defers cleanup/release (while preserving any primary export exception). Completed exports (`export_manifest.json`) are immutable and never touched during recovery.
- Records project/workflow IDs, `export_version`, schema ID/version, export formats, relative file paths, sizes, SHA-256 checksums, record/split counts, `encoding_metadata`, report references, `commercial_ready=false`, and `release_ready=false`.

