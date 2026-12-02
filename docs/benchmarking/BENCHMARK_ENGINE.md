# Dataset Profiling & Benchmarking Engine

## Overview

`backend/app/benchmarking/` implements deterministic dataset profiling, transparent quality metrics, optional reproducible splitting, and cross-split leakage detection.

## Modules

- **`DatasetProfiler` (`profiler.py`):** Computes total/unique/duplicate counts, dataset byte size, schema validity %, origin/category/label distributions, class imbalance ratio, and per-field missing/empty/type/length/word statistics.
- **`QualityMetricsCalculator` (`metrics.py`):** Computes `completeness`, `uniqueness`, `schema_compliance`, `structural_consistency`, `duplicate_rate`, `data_coverage`, and `class_category_balance` with explicit formulas and units. Dataset-type metrics cover `qa-pairs`, `instruction-tuning`, and `classification`. Model-performance metrics (`model_accuracy`, `macro_f1`) are explicitly marked `unsupported` when prediction/reference fields are absent.
- **`SplitGenerator` & `LeakageDetector` (`split_generator.py`):** Optional deterministic `train`/`validation`/`test` splitting with configurable ratios and `random_seed`, stratified splitting when class counts permit (explicitly reporting limitations when infeasible), and cross-split checks for duplicate IDs, exact records, normalized text, and potential label leakage.
- **`BenchmarkEngine` (`benchmark_engine.py`):** Persists `workflows/{workflow_id}/05_benchmark/dataset_profile.json`, `workflows/{workflow_id}/05_benchmark/benchmark_report.json`, and `workflows/{workflow_id}/05_benchmark/benchmark_report.md`.

