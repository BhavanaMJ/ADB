# Agent Catalog

| Order | Canonical ID | Mode | Prompt | Responsibility |
| --- | --- | --- | --- | --- |
| 1 | `planner` | LLM + Registry | `prompts/planner/v1.json` | Converts specifications into structured plans; pauses for clarification if critical fields are missing. |
| 2 | `researcher` | LLM | `prompts/researcher/v1.json` | Evaluates configured sources and documents provenance and licensing gaps without fabricating URLs. |
| 3 | `synthesizer` | LLM + Schema | `prompts/synthesizer/v1.json` | Generates candidate dataset batches conforming to the active schema and tags `origin="synthetic"`. |
| 4 | `curator` | Python | `prompts/curator/v1.json` | Normalizes whitespace, assigns stable `record_id`s, flags exact duplicates, and records an audit trail without deleting records. |
| 5 | `validator` | Python + Schema | `prompts/validator/v1.json` | Validates records against the registered schema, returning record-level findings and summary counts. |
| 6 | `reviewer` | LLM | `prompts/reviewer/v1.json` | Assesses quality, alignment, bias, and licensing concerns; returns `passed`, `passed_with_warnings`, `needs_revision`, or `blocked`. |
| 7 | `benchmarker` | Python (Phase 2 Handoff) | `prompts/benchmarker/v1.json` | Prepares evaluation handoff metadata; returns `unsupported` for Phase 3 benchmark methods without fabricating scores. |
| 8 | `exporter` | Python + Storage (Phase 2 Handoff) | `prompts/exporter/v1.json` | Verifies blocking prerequisites and writes `07_packaging/export_handoff_manifest.json` (`commercial_ready=false`). |
