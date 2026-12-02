"""Comprehensive tests for dataset profiling, metrics, splitting, and leakage detection."""

import json
from pathlib import Path

import pytest

from app.benchmarking import (
    BenchmarkEngine,
    LeakageDetector,
    SplitConfig,
    SplitGenerationError,
    SplitGenerator,
)
from app.core.config import Settings
from app.registries import SchemaRegistry
from app.storage import LocalStorage, StorageService


def test_benchmark_engine_all_dataset_types_and_empty_dataset(tmp_path: Path) -> None:
    """Verify profiling, quality metrics, unsupported metrics, and Markdown persistence."""
    reg = SchemaRegistry(Settings().resolved_schemas_dir)
    engine = BenchmarkEngine()

    # Empty dataset handled safely
    empty_report, _ = engine.run(
        records=[],
        dataset_name="Empty",
        dataset_type="qa-pairs",
        schema_id="qa-pairs",
        schema=reg.load_schema("qa-pairs"),
    )
    assert empty_report.profile.total_records == 0
    assert any(
        m.name == "model_accuracy" and not m.supported for m in empty_report.unsupported_metrics
    )

    # QA pairs
    qa_records = [
        {
            "record_id": "q1",
            "question": "What is SQLite?",
            "answer": "An embedded SQL database.",
            "category": "db",
            "origin": "synthetic",
        },
        {
            "record_id": "q2",
            "question": "What is Parquet?",
            "answer": "A columnar storage format.",
            "category": "storage",
            "origin": "sourced",
        },
    ]
    qa_report, _ = engine.run(
        records=qa_records,
        dataset_name="QA",
        dataset_type="qa-pairs",
        schema_id="qa-pairs",
        schema=reg.load_schema("qa-pairs"),
        valid_record_count=2,
    )
    assert qa_report.profile.total_records == 2
    assert qa_report.dataset_type_metrics["qa_completeness_ratio"] == 1.0
    assert qa_report.unsupported_metrics[0].status == "unsupported"

    # Instruction tuning
    inst_records = [
        {
            "record_id": "i1",
            "instruction": "Classify text",
            "input": "Hello world",
            "response": "Greeting",
            "origin": "synthetic",
        },
        {
            "record_id": "i2",
            "instruction": "Generate a title",
            "input": None,
            "response": "My Title",
            "origin": "synthetic",
        },
    ]
    inst_report, _ = engine.run(
        records=inst_records,
        dataset_name="Inst",
        dataset_type="instruction-tuning",
        schema_id="instruction-tuning",
        schema=reg.load_schema("instruction-tuning"),
    )
    assert inst_report.dataset_type_metrics["input_context_available_count"] == 1

    # Classification with imbalance
    cls_records = [
        {"record_id": "c1", "text": "Great!", "label": "pos", "origin": "synthetic"},
        {"record_id": "c2", "text": "Awesome!", "label": "pos", "origin": "synthetic"},
        {"record_id": "c3", "text": "Terrible!", "label": "neg", "origin": "synthetic"},
    ]
    cls_report, _ = engine.run(
        records=cls_records,
        dataset_name="Cls",
        dataset_type="classification",
        schema_id="classification",
        schema=reg.load_schema("classification"),
    )
    assert cls_report.dataset_type_metrics["num_classes"] == 2
    assert cls_report.dataset_type_metrics["class_imbalance_ratio"] == 2.0

    # Persist reports
    storage = StorageService(LocalStorage(tmp_path / "projects"))
    storage.create_project_workspace("bench-proj")
    paths = engine.persist_report(storage, "bench-proj", cls_report)
    profile_data = json.loads(storage.read_file("bench-proj", paths["dataset_profile"]))
    assert profile_data["total_records"] == 3
    assert "# Benchmark Report" in storage.read_file(
        "bench-proj", paths["benchmark_markdown"]
    ).decode("utf-8")


def test_deterministic_splitting_stratification_and_leakage_detection() -> None:
    """Verify reproducible splits, insufficient-class fallback, and leakage detection."""
    splitter = SplitGenerator()
    with pytest.raises(SplitGenerationError):
        splitter.generate(
            [{"record_id": "1"}],
            SplitConfig(enabled=True, train_ratio=0.5, validation_ratio=0.1, test_ratio=0.1),
        )

    # Stratified split when classes have enough records
    records = [
        {"record_id": f"pos-{i}", "text": f"Pos sample {i}", "label": "pos", "origin": "synthetic"}
        for i in range(6)
    ] + [
        {"record_id": f"neg-{i}", "text": f"Neg sample {i}", "label": "neg", "origin": "synthetic"}
        for i in range(6)
    ]
    cfg = SplitConfig(
        enabled=True,
        train_ratio=0.6,
        validation_ratio=0.2,
        test_ratio=0.2,
        random_seed=42,
        stratify_by="label",
    )
    res1 = splitter.generate(records, cfg)
    res2 = splitter.generate(records, cfg)
    assert res1.stratified_applied is True
    assert res1.splits == res2.splits
    train_ids = {r["record_id"] for r in res1.splits["train"]}
    val_ids = {r["record_id"] for r in res1.splits["validation"]}
    test_ids = {r["record_id"] for r in res1.splits["test"]}
    assert len(train_ids & val_ids) == 0
    assert len(train_ids & test_ids) == 0
    assert len(val_ids & test_ids) == 0
    assert len(train_ids | val_ids | test_ids) == 12

    # Insufficient class counts -> must NOT falsely claim stratification
    tiny = [
        {"record_id": "a1", "text": "Only one in class A", "label": "A", "origin": "synthetic"},
        {"record_id": "b1", "text": "Class B one", "label": "B", "origin": "synthetic"},
        {"record_id": "b2", "text": "Class B two", "label": "B", "origin": "synthetic"},
        {"record_id": "b3", "text": "Class B three", "label": "B", "origin": "synthetic"},
    ]
    fallback_res = splitter.generate(tiny, cfg)
    assert fallback_res.stratified_applied is False
    assert any("not possible" in lim for lim in fallback_res.limitations)

    # Leakage detector catches exact, normalized, duplicate record_id, and label leakage
    leaks = LeakageDetector().detect(
        {
            "train": [
                {"record_id": "dup-id", "text": "Hello world", "label": "pos"},
            ],
            "test": [
                {"record_id": "dup-id", "text": "Hello   world", "label": "pos"},
            ],
        }
    )
    leak_types = {lf.leakage_type for lf in leaks}
    assert "duplicate_record_id_across_splits" in leak_types
    assert "normalized_text_overlap" in leak_types
    assert "potential_label_leakage" in leak_types
