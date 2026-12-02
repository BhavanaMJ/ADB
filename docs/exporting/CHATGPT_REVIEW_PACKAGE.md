# ChatGPT Independent QA Review Package

## Overview

`ReviewPackageGenerator` (`backend/app/exporting/review_package_generator.py`) produces a self-contained QA handoff archive at `08_chatgpt_review/chatgpt_review_package.zip` alongside `08_chatgpt_review/CHATGPT_REVIEW_RESULT.schema.json`.

## Package Contents & Security

Includes `dataset.jsonl`, `schema.json`, `README.md`, `validation_report.json`, `deduplication_report.json`, `benchmark_report.json`, `export_manifest.json`, `provenance_and_licensing.json`, `deduplication_audit.json`, `duplicate_records.jsonl`, sanitized `workflow_metadata.json`, `REVIEW_INSTRUCTIONS.md`, and `package_manifest.json` (with per-file SHA-256 hashes).

ZIP member validation strictly blocks path traversal (`..`, absolute paths) and sensitive/database files (`.env`, `.db`, `.sqlite`, `secret`, `api_key`, `credential`).

## Importing Review Results

`POST /api/v1/workflows/{workflow_run_id}/review-result` validates `ChatGPTReviewResult`:
- Requires `review_performed=true`.
- Requires `review_package_checksum` to match the exact SHA-256 of `chatgpt_review_package.zip`.
- Persists `08_chatgpt_review/CHATGPT_REVIEW_RESULT.json` and appends to `08_chatgpt_review/review_history.json`.
- Never infers approval from package generation and keeps `commercial_ready=false`.
