# Dataset Validation Engine

## Overview

`backend/app/validators/` provides deterministic schema, data quality, and provenance completeness validation without LLM calls.

## Components

- **`SchemaValidator` (`schema_validator.py`):** Validates records against any `DatasetSchemaDefinition` loaded from `SchemaRegistry` (`schemas/*.v1.json`). Enforces required fields, non-null constraints, strict runtime types (`bool` is rejected for `integer`/`number`), finite JSON-compatible values (`NaN`/`Infinity` rejected), `min_length`, `allowed_values`, duplicate `record_id`s, empty datasets, recursive nested `object` `properties` / `array` `items` / `nullable` constraints, and configurable `ExtraFieldPolicy` (`preserve_info`, `warn`, `error`).
- **`QualityValidator` (`quality_validator.py`):** Checks empty/whitespace-only text, abnormally short/long text, inconsistent whitespace, incomplete content, repetitive text, missing-value rates, and provenance completeness (`origin`, `license`, `source_id`/`source_url`).
- **`ValidationPipeline` (`validation_pipeline.py`):** Combines schema and quality findings into `ValidationReport` with explicit `ValidationStatus` (`passed`, `passed_with_warnings`, `failed`, `blocked`), severity counts, and deterministic Markdown rendering.

## Persisted Artifacts (Workflow-Scoped)

- `workflows/{workflow_id}/04_quality/validation_report.json`
- `workflows/{workflow_id}/04_quality/validation_report.md`

