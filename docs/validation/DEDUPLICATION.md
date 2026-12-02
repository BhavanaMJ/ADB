# Deduplication Pipeline

## Overview

`DuplicateDetector` (`backend/app/validators/duplicate_detector.py`) performs deterministic, non-destructive deduplication while preserving every original input record.

## Detection Stages

1. **Exact Duplicate Detection:** Canonical JSON serialization (`sort_keys=True`, `separators=(",", ":")`) hashed with SHA-256. Reordered keys produce identical hashes.
2. **Normalized Text Duplicate Detection:** Applies Unicode NFKC normalization, `\r\n` -> `\n` normalization, leading/trailing trim, whitespace collapsing, and optional case folding (`case_sensitive`). Meaningful punctuation is preserved.
3. **Optional Near-Duplicate Detection:** Disabled by default (`NEAR_DUPLICATE_ENABLED=false`). When enabled, computes deterministic token Jaccard similarity against `NEAR_DUPLICATE_THRESHOLD` (default `0.85`) and flags candidates (`flagged_near_duplicate`) without deleting them.

## Quarantining & Accounting

- Keeps one canonical record per duplicate group in `accepted_records`.
- Moves exact and normalized duplicates to `workflows/{workflow_id}/03_generation/rejected/duplicate_records.jsonl` with canonical ID, method, matching fields, and reason.
- Persists `workflows/{workflow_id}/04_quality/deduplication_report.json` and `workflows/{workflow_id}/06_audit/deduplication_audit.json` idempotently.
- Reconciles `input_record_count == accepted_record_count + rejected_duplicate_count`.

