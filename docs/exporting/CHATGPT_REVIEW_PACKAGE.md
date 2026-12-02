# ChatGPT Independent QA Review Package

## Overview

`ReviewPackageGenerator` (`backend/app/exporting/review_package_generator.py`) produces a self-contained, workflow- and export-version-scoped QA handoff archive at `workflows/{workflow_id}/07_packaging/v{N}/08_chatgpt_review/chatgpt_review_package.zip` alongside `CHATGPT_REVIEW_RESULT.schema.json`.

## Package Contents & ZIP Hardening

Includes `dataset.jsonl`, `schema.json`, `README.md`, `validation_report.json`, `deduplication_report.json`, `benchmark_report.json`, `export_manifest.json`, `provenance_and_licensing.json`, `deduplication_audit.json`, `duplicate_records.jsonl`, sanitized `workflow_metadata.json`, `CHATGPT_REVIEW_RESULT.schema.json` (inside the ZIP), `REVIEW_INSTRUCTIONS.md`, and `package_manifest.json` (with per-file SHA-256 hashes).

- **Fail-closed:** Missing mandatory reports (`validation_report.json`, `deduplication_report.json`, `benchmark_report.json`, `deduplication_audit.json`, `export_manifest.json`) raise `ReviewPackageError`.
- **Late / Idempotent Package Generation:** If an export was first created with `include_review_package=False` and later requested with `include_review_package=True` for the same specification, `ExportService` preserves the existing export version `v{N}` and generates/verifies `v{N}/08_chatgpt_review/chatgpt_review_package.zip` without creating a new dataset version. During fresh exports, `ExportService` verifies lease health and reservation ownership before generating the review package so a fenced/expired exporter cannot write `08_chatgpt_review/` over a newer owner's version. If the ZIP already exists, it is reopened and verified (`verify_existing_package`) rather than silently overwritten.
- **ZIP verification:** Every generated ZIP is reopened to verify mandatory members, per-member SHA-256s, dataset content, absence of secrets/DB files, and outer ZIP SHA-256.
- **Hardened extraction (`safe_extract_zip`):** Rejects `..`/backslash/absolute paths, forbidden `.env`/`.db`/`.sqlite`/secret names, duplicate member paths, symlink entries, oversized members/totals, and overwriting existing files.

## Separated Review Import & Explicit Acceptance

1. **Import (`POST /api/v1/workflows/{workflow_run_id}/review-result`):** Validates `ChatGPTReviewResult` (`review_performed=true`, matching `workflow_id`, exact ZIP SHA-256) and persists an `ImportedReviewEnvelope` with `verified_by_operator=false`, `accepted=false`, and `review_state="review_result_imported_unverified"` (for `approved` submissions) in `review_history.json`.
2. **Explicit Operator Acceptance (`POST /api/v1/workflows/{workflow_run_id}/review-accept`):** Requires `review_result_id`, matching `review_package_checksum`, `operator_id`, and `confirm_operator_reviewed=true`. Appends an auditable acceptance event to `review_history.json`, writes `CHATGPT_REVIEW_ACCEPTANCE.json`, and sets `review_state="review_accepted"` while keeping `commercial_ready=false` and `release_ready=false`.

