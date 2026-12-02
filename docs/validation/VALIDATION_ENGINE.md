# Dataset Validation Engine

## Overview

`backend/app/validators/` provides deterministic schema, data quality, and provenance completeness validation without LLM calls.

## Components

- **`SchemaValidator` (`schema_validator.py`) & `SchemaRegistry.validate_record()`:** Deterministic validation against any `DatasetSchemaDefinition` (`schemas/*.v1.json`). Enforces strict runtime types (`bool` rejected for `integer`/`number`), finite JSON-compatible values (`NaN`/`Infinity` rejected), `min_length`, `allowed_values`, duplicate `record_id`s, empty datasets, recursive nested `object` `properties` / `array` `items`, and consistent `(required, nullable)` semantics:
  - `required=true, nullable=false`: key must exist and cannot be `null`.
  - `required=true, nullable=true`: key must exist; `null` is allowed.
  - `required=false, nullable=false`: key may be absent; explicit `null` is invalid.
  - `required=false, nullable=true`: key may be absent or `null`.
- **`QualityValidator` (`quality_validator.py`):** Checks empty/whitespace-only text, abnormally short/long text, inconsistent whitespace, incomplete content, repetitive text, missing-value rates, and provenance completeness (`origin`, `license`, `source_id`/`source_url`).
- **`ValidationPipeline` (`validation_pipeline.py`):** Combines schema and quality findings into `ValidationReport` with explicit `ValidationStatus` (`passed`, `passed_with_warnings`, `failed`, `blocked`), severity counts, and deterministic Markdown rendering.

## Persisted Artifacts (Workflow-Scoped)

- `workflows/{workflow_id}/04_quality/validation_report.json`
- `workflows/{workflow_id}/04_quality/validation_report.md`

