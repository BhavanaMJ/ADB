"""Comprehensive tests for deterministic schema/quality validation and deduplication."""

import json
import math
from pathlib import Path

import pytest

from app.core.config import Settings
from app.registries import SchemaRegistry
from app.registries.exceptions import SchemaNotFoundError, SchemaValidationError
from app.storage import LocalStorage, StorageService
from app.validators import (
    DeduplicationConfig,
    DuplicateDetector,
    ExtraFieldPolicy,
    ValidationPipeline,
    ValidationStatus,
)


def _schemas_dir() -> Path:
    return Settings().resolved_schemas_dir


def test_schema_validation_edge_cases_and_registered_schemas(tmp_path: Path) -> None:
    """Validate all 3 registered schemas, bool-vs-int, NaN, extra fields, and empty datasets."""
    reg = SchemaRegistry(_schemas_dir())
    pipeline = ValidationPipeline()

    # 1. Empty dataset never passes
    empty_report = pipeline.validate(
        schema_registry=reg,
        schema_id="qa-pairs",
        records=[],
    )
    assert empty_report.passed is False
    assert empty_report.status == ValidationStatus.BLOCKED

    # 2. All three registered schemas pass valid records
    qa_report = pipeline.validate(
        schema_registry=reg,
        schema_id="qa-pairs",
        records=[
            {
                "record_id": "qa-1",
                "question": "What is ADB?",
                "answer": "Autonomous Dataset Builder.",
                "category": "overview",
                "origin": "synthetic",
                "extra_meta": {"nested": [1, 2, 3]},
            }
        ],
    )
    assert qa_report.passed is True
    assert qa_report.status == ValidationStatus.PASSED
    assert any(f.rule_id == "SCHEMA_EXTRA_FIELDS" for f in qa_report.findings)

    inst_report = pipeline.validate(
        schema_registry=reg,
        schema_id="instruction-tuning",
        records=[
            {
                "record_id": "in-1",
                "instruction": "Summarize the text.",
                "input": None,
                "response": "Short summary.",
                "origin": "transformed",
            }
        ],
    )
    assert inst_report.passed is True

    cls_report = pipeline.validate(
        schema_registry=reg,
        schema_id="classification",
        records=[
            {
                "record_id": "cl-1",
                "text": "The service works great!",
                "label": "positive",
                "origin": "sourced",
                "source_id": "local-eval-1",
            }
        ],
    )
    assert cls_report.passed is True

    # 3. Extra field policy ERROR blocks undeclared fields
    strict_extra = pipeline.validate(
        schema_registry=reg,
        schema_id="qa-pairs",
        records=[
            {
                "record_id": "qa-1",
                "question": "What is ADB?",
                "answer": "Autonomous Dataset Builder.",
                "category": "overview",
                "origin": "synthetic",
                "unexpected": "val",
            }
        ],
        extra_field_policy=ExtraFieldPolicy.ERROR,
    )
    assert strict_extra.passed is False
    assert strict_extra.status == ValidationStatus.BLOCKED

    # 4. Unknown schema & invalid schema definition
    with pytest.raises(SchemaNotFoundError):
        pipeline.validate(schema_registry=reg, schema_id="does-not-exist", records=[])

    bad_schemas = tmp_path / "bad_schemas"
    bad_schemas.mkdir()
    (bad_schemas / "custom.v1.json").write_text("{not valid json", encoding="utf-8")
    with pytest.raises(SchemaValidationError):
        SchemaRegistry(bad_schemas).load_schema("custom", "v1")

    # 5. Bool must NOT pass integer field; NaN/Inf, duplicate IDs, null, min_length, allowed_values
    custom_dir = tmp_path / "custom_schemas"
    custom_dir.mkdir()
    (custom_dir / "typed.v1.json").write_text(
        json.dumps(
            {
                "schema_id": "typed",
                "version": "v1",
                "title": "Typed",
                "description": "Typed schema",
                "fields": [
                    {
                        "name": "record_id",
                        "field_type": "string",
                        "required": True,
                        "min_length": 1,
                    },
                    {"name": "count", "field_type": "integer", "required": True},
                    {"name": "score", "field_type": "number", "required": True},
                    {
                        "name": "origin",
                        "field_type": "string",
                        "required": True,
                        "allowed_values": ["synthetic", "sourced", "transformed"],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    custom_reg = SchemaRegistry(custom_dir)
    bad_records = [
        {"record_id": "r1", "count": True, "score": math.nan, "origin": "bad_origin"},
        {"record_id": "r1", "count": 5, "score": 1.0, "origin": "synthetic"},
        {"record_id": "r2", "count": None, "score": 2.0, "origin": "synthetic"},
    ]
    edge_report = pipeline.validate(
        schema_registry=custom_reg,
        schema_id="typed",
        records=bad_records,  # type: ignore[arg-type]
    )
    assert edge_report.passed is False
    rule_ids = {f.rule_id for f in edge_report.findings}
    assert "SCHEMA_FIELD_TYPE" in rule_ids
    assert "SCHEMA_NON_JSON_VALUE" in rule_ids
    assert "SCHEMA_ALLOWED_VALUES" in rule_ids
    assert "SCHEMA_DUPLICATE_RECORD_ID" in rule_ids
    assert "SCHEMA_REQUIRED_FIELD_MISSING" in rule_ids

    # Persist JSON & Markdown report
    storage = StorageService(LocalStorage(tmp_path / "projects"))
    storage.create_project_workspace("val-proj")
    paths = pipeline.persist_report(storage, "val-proj", edge_report)
    assert json.loads(storage.read_file("val-proj", paths["validation_json"]))["passed"] is False
    assert "# Validation Report" in storage.read_file(
        "val-proj", paths["validation_markdown"]
    ).decode("utf-8")


def test_deduplication_exact_normalized_near_and_idempotency(tmp_path: Path) -> None:
    """Test exact (reordered keys), normalized (unicode/whitespace/case), near-dup & idempotency."""
    detector = DuplicateDetector()
    records = [
        {
            "record_id": "r1",
            "question": "What is   ADB?",
            "answer": "Autonomous Dataset Builder.",
            "category": "general",
            "origin": "synthetic",
        },
        # Exact duplicate with reordered keys
        {
            "origin": "synthetic",
            "category": "general",
            "answer": "Autonomous Dataset Builder.",
            "question": "What is   ADB?",
            "record_id": "r2",
        },
        # Normalized duplicate (Unicode NFKC fullwidth + extra whitespace + case difference)
        {
            "record_id": "r3",
            "question": "ｗｈａｔ  is adb?",
            "answer": "autonomous\ndataset builder.",
            "category": "general",
            "origin": "synthetic",
        },
        # Near-duplicate (not deleted, only flagged when near_duplicate_enabled=True)
        {
            "record_id": "r4",
            "question": "What is ADB platform used for?",
            "answer": "Autonomous Dataset Builder.",
            "category": "general",
            "origin": "synthetic",
        },
    ]

    cfg = DeduplicationConfig(
        enabled=True,
        normalize_text=True,
        case_sensitive=False,
        near_duplicate_enabled=True,
        near_duplicate_threshold=0.5,
    )
    report1 = detector.run(records, config=cfg, workflow_id="wf-1", project_id="p-1")
    report2 = detector.run(records, config=cfg, workflow_id="wf-1", project_id="p-1")

    assert report1.metrics.input_record_count == 4
    assert report1.metrics.exact_duplicate_count == 1
    assert report1.metrics.normalized_duplicate_count == 1
    assert report1.metrics.rejected_duplicate_count == 2
    assert report1.metrics.accepted_record_count == 2
    assert report1.metrics.near_duplicate_candidate_count == 1
    assert [r["record_id"] for r in report1.accepted_records] == ["r1", "r4"]
    assert [r["record_id"] for r in report1.rejected_records] == ["r2", "r3"]

    # Idempotent persistence
    storage = StorageService(LocalStorage(tmp_path / "projects"))
    storage.create_project_workspace("dedup-proj")
    paths1 = detector.persist_report(storage, "dedup-proj", report1)
    paths2 = detector.persist_report(storage, "dedup-proj", report2)
    assert paths1 == paths2

    rejected_lines = (
        storage.read_file("dedup-proj", paths1["rejected_duplicates"]).decode("utf-8").splitlines()
    )
    assert len(rejected_lines) == 2
    audit_data = json.loads(storage.read_file("dedup-proj", paths1["deduplication_audit"]))
    assert len(audit_data["audit_entries"]) == 3


def test_nested_schema_validation_and_malformed_records(tmp_path: Path) -> None:
    """Validate nested object properties, array items, nullability, and malformed records."""
    schemas_dir = tmp_path / "nested_schemas"
    schemas_dir.mkdir()
    (schemas_dir / "nested.v1.json").write_text(
        json.dumps(
            {
                "schema_id": "nested",
                "version": "v1",
                "title": "Nested Schema",
                "description": "Schema with nested object and array item constraints",
                "fields": [
                    {
                        "name": "record_id",
                        "field_type": "string",
                        "required": True,
                        "min_length": 1,
                    },
                    {
                        "name": "meta",
                        "field_type": "object",
                        "required": True,
                        "properties": {
                            "author": {
                                "name": "author",
                                "field_type": "string",
                                "required": True,
                                "min_length": 2,
                            },
                            "tier": {
                                "name": "tier",
                                "field_type": "string",
                                "required": True,
                                "allowed_values": ["free", "standard"],
                            },
                            "notes": {
                                "name": "notes",
                                "field_type": "string",
                                "required": False,
                                "nullable": True,
                            },
                            "retries": {
                                "name": "retries",
                                "field_type": "integer",
                                "required": True,
                            },
                        },
                    },
                    {
                        "name": "tags",
                        "field_type": "array",
                        "required": True,
                        "items": {
                            "name": "tag",
                            "field_type": "string",
                            "min_length": 2,
                            "nullable": False,
                        },
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    reg = SchemaRegistry(schemas_dir)
    pipeline = ValidationPipeline()

    # Valid nested record (including nullable nested property set to None)
    ok_report = pipeline.validate(
        schema_registry=reg,
        schema_id="nested",
        records=[
            {
                "record_id": "n-1",
                "meta": {"author": "Alice", "tier": "free", "notes": None, "retries": 2},
                "tags": ["qa", "local"],
            }
        ],
    )
    assert ok_report.passed is True

    # Invalid nested cases + malformed non-dict record
    bad_report = pipeline.validate(
        schema_registry=reg,
        schema_id="nested",
        records=[
            "not-a-dict",
            {
                "record_id": "n-2",
                "meta": {
                    "author": "A",  # min_length fail
                    "tier": "enterprise",  # allowed_values fail
                    "retries": True,  # bool must not pass integer
                    # missing required "author"? no, present; test missing below
                },
                "tags": [123, None],  # invalid item type + disallowed null
            },
            {
                "record_id": "n-3",
                "meta": {"tier": "free", "retries": 1},  # missing required nested "author"
                "tags": ["ok"],
            },
        ],
    )
    assert bad_report.passed is False
    assert bad_report.invalid_records == 3
    rules = {f.rule_id for f in bad_report.findings}
    assert "SCHEMA_INVALID_RECORD_STRUCTURE" in rules
    assert "SCHEMA_MIN_LENGTH" in rules
    assert "SCHEMA_ALLOWED_VALUES" in rules
    assert "SCHEMA_FIELD_TYPE" in rules
    assert "SCHEMA_NESTED_CONSTRAINT" in rules
    assert "SCHEMA_REQUIRED_FIELD_MISSING" in rules


def test_nullable_schema_semantics_four_combinations(tmp_path: Path) -> None:
    """Verify all 4 (required, nullable) combinations across top-level, nested, and array items."""
    schemas_dir = tmp_path / "null_schemas"
    schemas_dir.mkdir()
    (schemas_dir / "nullmatrix.v1.json").write_text(
        json.dumps(
            {
                "schema_id": "nullmatrix",
                "version": "v1",
                "title": "Nullable Matrix",
                "description": "All 4 required/nullable combinations",
                "fields": [
                    {
                        "name": "record_id",
                        "field_type": "string",
                        "required": True,
                        "nullable": False,
                    },
                    {
                        "name": "req_nonnull",
                        "field_type": "string",
                        "required": True,
                        "nullable": False,
                    },
                    {
                        "name": "req_null",
                        "field_type": "string",
                        "required": True,
                        "nullable": True,
                    },
                    {
                        "name": "opt_nonnull",
                        "field_type": "string",
                        "required": False,
                        "nullable": False,
                    },
                    {
                        "name": "opt_null",
                        "field_type": "string",
                        "required": False,
                        "nullable": True,
                    },
                    {
                        "name": "obj",
                        "field_type": "object",
                        "required": True,
                        "nullable": False,
                        "properties": {
                            "p_req_null": {
                                "name": "p_req_null",
                                "field_type": "integer",
                                "required": True,
                                "nullable": True,
                            },
                            "p_opt_nonnull": {
                                "name": "p_opt_nonnull",
                                "field_type": "integer",
                                "required": False,
                                "nullable": False,
                            },
                        },
                    },
                    {
                        "name": "arr_nullable",
                        "field_type": "array",
                        "required": True,
                        "nullable": False,
                        "items": {
                            "name": "el",
                            "field_type": "string",
                            "nullable": True,
                        },
                    },
                ],
            }
        ),
        encoding="utf-8",
    )
    reg = SchemaRegistry(schemas_dir)
    schema = reg.load_schema("nullmatrix")
    pipeline = ValidationPipeline()

    # Valid: req_null=None (key present!), opt_nonnull absent, opt_null=None,
    # nested p_req_null=None, p_opt_nonnull absent, arr_nullable has None element
    valid_rec = {
        "record_id": "ok-1",
        "req_nonnull": "hello",
        "req_null": None,
        "opt_null": None,
        "obj": {"p_req_null": None},
        "arr_nullable": ["a", None, "b"],
    }
    assert reg.validate_record(schema, valid_rec) == []
    assert pipeline.validate(
        schema_registry=reg, schema_id="nullmatrix", records=[valid_rec]
    ).passed

    # Invalid 1: req_null missing completely (required=True, nullable=True still requires key!)
    missing_req_null = {
        "record_id": "bad-1",
        "req_nonnull": "hello",
        "obj": {"p_req_null": 1},
        "arr_nullable": ["a"],
    }
    assert len(reg.validate_record(schema, missing_req_null)) >= 1
    assert not pipeline.validate(
        schema_registry=reg, schema_id="nullmatrix", records=[missing_req_null]
    ).passed

    # Invalid 2: opt_nonnull explicitly None (required=False, nullable=False rejects None!)
    explicit_null_opt = {
        "record_id": "bad-2",
        "req_nonnull": "hello",
        "req_null": "x",
        "opt_nonnull": None,
        "obj": {"p_req_null": 1, "p_opt_nonnull": None},
        "arr_nullable": ["a"],
    }
    reg_issues = reg.validate_record(schema, explicit_null_opt)
    assert any(i.field == "opt_nonnull" for i in reg_issues)
    assert any(i.field == "obj.p_opt_nonnull" for i in reg_issues)
    val_rep = pipeline.validate(
        schema_registry=reg, schema_id="nullmatrix", records=[explicit_null_opt]
    )
    assert not val_rep.passed
    assert any(f.field == "opt_nonnull" for f in val_rep.findings)
    assert any(f.field == "obj.p_opt_nonnull" for f in val_rep.findings)

