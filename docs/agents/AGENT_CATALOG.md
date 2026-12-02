# Agent Catalog

| Order | Canonical ID | Mode | Prompt | Responsibility |
| --- | --- | --- | --- | --- |
| 1 | `planner` | LLM + Registry | `prompts/planner/v1.json` | Converts specifications into structured plans; pauses for clarification if critical fields are missing. |
| 2 | `researcher` | LLM | `prompts/researcher/v1.json` | Evaluates configured sources and documents provenance and licensing gaps without fabricating URLs. |
| 3 | `synthesizer` | LLM + Schema | `prompts/synthesizer/v1.json` | Generates candidate dataset batches conforming to the active schema and tags `origin="synthetic"`. |
| 4 | `curator` | Python | `prompts/curator/v1.json` | Normalizes whitespace, assigns stable `record_id`s, runs exact/normalized/near-duplicate detection via `DuplicateDetector`, and quarantines duplicates with an audit trail. |
| 5 | `validator` | Python + Schema | `prompts/validator/v1.json` | Runs `ValidationPipeline` (schema, quality, and provenance checks) and persists `04_quality/validation_report.json` and `.md`. |
| 6 | `reviewer` | LLM | `prompts/reviewer/v1.json` | Assesses quality, alignment, bias, and licensing concerns; returns `passed`, `passed_with_warnings`, `needs_revision`, or `blocked`. |
| 7 | `benchmarker` | Python | `prompts/benchmarker/v1.json` | Runs `BenchmarkEngine` for profiling, transparent quality metrics, optional splits, and cross-split leakage detection (`05_benchmark/`). |
| 8 | `exporter` | Python + Storage | `prompts/exporter/v1.json` | Verifies blocking gates and runs `ExportService` (JSONL, Parquet, Hugging Face, Dataset Card, `export_manifest.json`, and ChatGPT Review ZIP with `commercial_ready=false`). |
