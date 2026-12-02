"""Deterministic schema validation using SchemaRegistry definitions."""

import json
import math
from typing import Any

from app.registries import DatasetSchemaDefinition, SchemaFieldSpec
from app.validators.models import ExtraFieldPolicy, FindingSeverity, ValidationFinding


def _matches_schema_type(value: Any, expected_type: str) -> bool:
    """Strictly check Python runtime value against schema field_type (bool != int)."""
    if expected_type == "string":
        return isinstance(value, str)
    if expected_type == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected_type == "number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(float(value))
        )
    if expected_type == "boolean":
        return isinstance(value, bool)
    if expected_type == "array":
        return isinstance(value, list)
    if expected_type == "object":
        return isinstance(value, dict)
    return False


def _find_non_json_values(value: Any, path: str = "") -> list[str]:
    """Recursively detect non-JSON-compatible values (NaN, Inf, non-serializable types)."""
    bad_paths: list[str] = []
    if value is None or isinstance(value, (str, bool, int)):
        return bad_paths
    if isinstance(value, float):
        if not math.isfinite(value):
            bad_paths.append(path or "<root>")
        return bad_paths
    if isinstance(value, list):
        for idx, item in enumerate(value):
            bad_paths.extend(_find_non_json_values(item, f"{path}[{idx}]"))
        return bad_paths
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                bad_paths.append(f"{path}.<non-str-key:{type(k).__name__}>")
            else:
                child = f"{path}.{k}" if path else k
                bad_paths.extend(_find_non_json_values(v, child))
        return bad_paths
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError):
        bad_paths.append(path or "<root>")
    return bad_paths


class SchemaValidator:
    """Validates dataset records deterministically against a DatasetSchemaDefinition."""

    RULES_EXECUTED: tuple[str, ...] = (
        "SCHEMA_EMPTY_DATASET",
        "SCHEMA_INVALID_RECORD_STRUCTURE",
        "SCHEMA_NON_JSON_VALUE",
        "SCHEMA_DUPLICATE_RECORD_ID",
        "SCHEMA_REQUIRED_FIELD_MISSING",
        "SCHEMA_FIELD_TYPE",
        "SCHEMA_MIN_LENGTH",
        "SCHEMA_ALLOWED_VALUES",
        "SCHEMA_EXTRA_FIELDS",
    )

    def validate(
        self,
        schema: DatasetSchemaDefinition,
        records: list[Any],
        *,
        extra_field_policy: ExtraFieldPolicy = ExtraFieldPolicy.PRESERVE_INFO,
    ) -> tuple[list[ValidationFinding], set[int]]:
        """Validate all records against schema, returning findings and invalid record indices."""
        findings: list[ValidationFinding] = []
        invalid_indices: set[int] = set()

        if not records:
            findings.append(
                ValidationFinding(
                    rule_id="SCHEMA_EMPTY_DATASET",
                    severity=FindingSeverity.ERROR,
                    message="Dataset contains zero records; empty datasets cannot pass validation.",
                    recommended_correction="Generate or import at least one valid record.",
                    blocking=True,
                )
            )
            return findings, invalid_indices

        declared_fields: dict[str, SchemaFieldSpec] = {spec.name: spec for spec in schema.fields}
        seen_ids: dict[str, int] = {}

        for idx, record in enumerate(records):
            if not isinstance(record, dict):
                invalid_indices.add(idx)
                findings.append(
                    ValidationFinding(
                        rule_id="SCHEMA_INVALID_RECORD_STRUCTURE",
                        severity=FindingSeverity.ERROR,
                        record_id=f"row-{idx + 1}",
                        message=(
                            f"Record at index {idx} must be a JSON object, "
                            f"got {type(record).__name__}."
                        ),
                        recommended_correction="Ensure every dataset record is a JSON dictionary.",
                        blocking=True,
                    )
                )
                continue

            raw_id = record.get("record_id")
            rec_id = str(raw_id) if raw_id not in (None, "") else f"row-{idx + 1}"

            if isinstance(raw_id, str) and raw_id.strip():
                if raw_id in seen_ids:
                    invalid_indices.add(idx)
                    findings.append(
                        ValidationFinding(
                            rule_id="SCHEMA_DUPLICATE_RECORD_ID",
                            severity=FindingSeverity.ERROR,
                            record_id=raw_id,
                            field="record_id",
                            message=(
                                f"Duplicate record_id {raw_id!r} (first seen at index "
                                f"{seen_ids[raw_id]})."
                            ),
                            recommended_correction=(
                                "Assign a unique stable record_id to each record."
                            ),
                            blocking=True,
                        )
                    )
                else:
                    seen_ids[raw_id] = idx

            non_json_paths = _find_non_json_values(record)
            if non_json_paths:
                invalid_indices.add(idx)
                for bad_path in non_json_paths:
                    findings.append(
                        ValidationFinding(
                            rule_id="SCHEMA_NON_JSON_VALUE",
                            severity=FindingSeverity.ERROR,
                            record_id=rec_id,
                            field=bad_path,
                            message=(
                                f"Field {bad_path!r} contains a non-JSON-compatible value "
                                "(e.g. NaN, Infinity, or unsupported object)."
                            ),
                            recommended_correction=(
                                "Replace non-finite numbers or unsupported objects with valid JSON."
                            ),
                            blocking=True,
                        )
                    )

            for spec in schema.fields:
                if spec.name not in record or record[spec.name] is None:
                    if spec.required:
                        invalid_indices.add(idx)
                        findings.append(
                            ValidationFinding(
                                rule_id="SCHEMA_REQUIRED_FIELD_MISSING",
                                severity=FindingSeverity.ERROR,
                                record_id=rec_id,
                                field=spec.name,
                                message=f"Missing or null required field {spec.name!r}.",
                                recommended_correction=(
                                    f"Populate non-null value for required field {spec.name!r}."
                                ),
                                blocking=True,
                            )
                        )
                    continue

                value = record[spec.name]
                if not _matches_schema_type(value, spec.field_type):
                    invalid_indices.add(idx)
                    findings.append(
                        ValidationFinding(
                            rule_id="SCHEMA_FIELD_TYPE",
                            severity=FindingSeverity.ERROR,
                            record_id=rec_id,
                            field=spec.name,
                            message=(
                                f"Field {spec.name!r} expected type {spec.field_type}, "
                                f"got {type(value).__name__}."
                            ),
                            recommended_correction=(
                                f"Convert field {spec.name!r} to {spec.field_type}."
                            ),
                            blocking=True,
                        )
                    )
                    continue

                if (
                    spec.field_type == "string"
                    and spec.min_length is not None
                    and len(value) < spec.min_length
                ):
                    invalid_indices.add(idx)
                    findings.append(
                        ValidationFinding(
                            rule_id="SCHEMA_MIN_LENGTH",
                            severity=FindingSeverity.ERROR,
                            record_id=rec_id,
                            field=spec.name,
                            message=(
                                f"Field {spec.name!r} length {len(value)} is below "
                                f"minimum length {spec.min_length}."
                            ),
                            recommended_correction=(
                                f"Provide at least {spec.min_length} characters for {spec.name!r}."
                            ),
                            blocking=True,
                        )
                    )

                if spec.allowed_values is not None and str(value) not in spec.allowed_values:
                    invalid_indices.add(idx)
                    findings.append(
                        ValidationFinding(
                            rule_id="SCHEMA_ALLOWED_VALUES",
                            severity=FindingSeverity.ERROR,
                            record_id=rec_id,
                            field=spec.name,
                            message=(
                                f"Field {spec.name!r} value {value!r} is not in allowed values "
                                f"{spec.allowed_values}."
                            ),
                            recommended_correction=(
                                f"Set {spec.name!r} to one of {spec.allowed_values}."
                            ),
                            blocking=True,
                        )
                    )

            extra_keys = sorted(k for k in record if k not in declared_fields)
            if extra_keys:
                if extra_field_policy == ExtraFieldPolicy.ERROR:
                    invalid_indices.add(idx)
                    sev = FindingSeverity.ERROR
                    blocking = True
                elif extra_field_policy == ExtraFieldPolicy.WARN:
                    sev = FindingSeverity.WARNING
                    blocking = False
                else:
                    sev = FindingSeverity.INFO
                    blocking = False

                findings.append(
                    ValidationFinding(
                        rule_id="SCHEMA_EXTRA_FIELDS",
                        severity=sev,
                        record_id=rec_id,
                        field=",".join(extra_keys),
                        message=(
                            f"Record preserves undeclared additional fields: {extra_keys}."
                        ),
                        recommended_correction=(
                            "Remove undeclared fields or register them in the dataset schema."
                        ),
                        blocking=blocking,
                    )
                )

        return findings, invalid_indices
