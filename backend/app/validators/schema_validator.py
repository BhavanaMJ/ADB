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
        "SCHEMA_TAXONOMY_LABEL",
        "SCHEMA_NESTED_CONSTRAINT",
        "SCHEMA_EXTRA_FIELDS",
    )

    def _validate_field_value(
        self,
        *,
        spec: SchemaFieldSpec,
        value: Any,
        field_path: str,
        rec_id: str,
        idx: int,
        findings: list[ValidationFinding],
        invalid_indices: set[int],
    ) -> None:
        """Recursively validate scalar, array, and object field constraints."""
        if not _matches_schema_type(value, spec.field_type):
            invalid_indices.add(idx)
            findings.append(
                ValidationFinding(
                    rule_id="SCHEMA_FIELD_TYPE",
                    severity=FindingSeverity.ERROR,
                    record_id=rec_id,
                    field=field_path,
                    message=(
                        f"Field {field_path!r} expected type {spec.field_type}, "
                        f"got {type(value).__name__}."
                    ),
                    recommended_correction=f"Convert field {field_path!r} to {spec.field_type}.",
                    blocking=True,
                )
            )
            return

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
                    field=field_path,
                    message=(
                        f"Field {field_path!r} length {len(value)} is below "
                        f"minimum length {spec.min_length}."
                    ),
                    recommended_correction=(
                        f"Provide at least {spec.min_length} characters for {field_path!r}."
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
                    field=field_path,
                    message=(
                        f"Field {field_path!r} value {value!r} is not in allowed values "
                        f"{spec.allowed_values}."
                    ),
                    recommended_correction=(
                        f"Set {field_path!r} to one of {spec.allowed_values}."
                    ),
                    blocking=True,
                )
            )

        if spec.field_type == "object" and spec.properties:
            for prop_name, prop_spec in spec.properties.items():
                prop_path = f"{field_path}.{prop_name}"
                if prop_name not in value:
                    if prop_spec.required:
                        invalid_indices.add(idx)
                        findings.append(
                            ValidationFinding(
                                rule_id="SCHEMA_REQUIRED_FIELD_MISSING",
                                severity=FindingSeverity.ERROR,
                                record_id=rec_id,
                                field=prop_path,
                                message=f"Missing required nested property {prop_path!r}.",
                                recommended_correction=(
                                    f"Populate nested property {prop_path!r}."
                                ),
                                blocking=True,
                            )
                        )
                    continue
                prop_val = value[prop_name]
                if prop_val is None:
                    if not prop_spec.nullable:
                        invalid_indices.add(idx)
                        findings.append(
                            ValidationFinding(
                                rule_id="SCHEMA_NESTED_CONSTRAINT",
                                severity=FindingSeverity.ERROR,
                                record_id=rec_id,
                                field=prop_path,
                                message=f"Nested property {prop_path!r} cannot be null.",
                                recommended_correction=(
                                    f"Provide a non-null value for {prop_path!r}."
                                ),
                                blocking=True,
                            )
                        )
                    continue
                self._validate_field_value(
                    spec=prop_spec,
                    value=prop_val,
                    field_path=prop_path,
                    rec_id=rec_id,
                    idx=idx,
                    findings=findings,
                    invalid_indices=invalid_indices,
                )

        if spec.field_type == "array" and spec.items is not None:
            for elem_idx, elem in enumerate(value):
                elem_path = f"{field_path}[{elem_idx}]"
                if elem is None:
                    if not spec.items.nullable:
                        invalid_indices.add(idx)
                        findings.append(
                            ValidationFinding(
                                rule_id="SCHEMA_NESTED_CONSTRAINT",
                                severity=FindingSeverity.ERROR,
                                record_id=rec_id,
                                field=elem_path,
                                message=f"Array element {elem_path!r} cannot be null.",
                                recommended_correction=(
                                    f"Provide a non-null {spec.items.field_type} at {elem_path!r}."
                                ),
                                blocking=True,
                            )
                        )
                    continue
                self._validate_field_value(
                    spec=spec.items,
                    value=elem,
                    field_path=elem_path,
                    rec_id=rec_id,
                    idx=idx,
                    findings=findings,
                    invalid_indices=invalid_indices,
                )

    def _resolve_taxonomy_constraint(
        self,
        schema: DatasetSchemaDefinition,
        taxonomy: dict[str, Any] | None,
    ) -> tuple[str | None, list[str], bool]:
        """Resolve (label_field, allowed_labels, has_declared_labels) from spec taxonomy."""
        if not isinstance(taxonomy, dict) or not taxonomy:
            return None, [], False
        labels: list[str] = []
        for key in ("classes", "intents", "labels", "categories"):
            val = taxonomy.get(key)
            if isinstance(val, list):
                labels = [str(v).strip() for v in val if str(v).strip()]
                if labels:
                    break
        if not labels:
            dist = taxonomy.get("target_distribution")
            if isinstance(dist, dict):
                labels = [str(k).strip() for k in dist if str(k).strip()]
        if not labels:
            return None, [], False

        for key in ("label_field", "category_field"):
            raw_field = taxonomy.get(key)
            if isinstance(raw_field, str) and raw_field.strip():
                return raw_field.strip(), labels, True

        candidates = ("label", "intent", "category", "class", "topic", "target", "segment")
        for field in schema.fields:
            if field.name in candidates:
                return field.name, labels, True
        return None, labels, True

    def validate(
        self,
        schema: DatasetSchemaDefinition,
        records: list[Any],
        *,
        extra_field_policy: ExtraFieldPolicy = ExtraFieldPolicy.PRESERVE_INFO,
        taxonomy: dict[str, Any] | None = None,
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
        tax_field, tax_labels, has_tax_labels = self._resolve_taxonomy_constraint(schema, taxonomy)
        tax_label_set = set(tax_labels)
        if has_tax_labels and tax_field is None:
            findings.append(
                ValidationFinding(
                    rule_id="SCHEMA_TAXONOMY_LABEL",
                    severity=FindingSeverity.ERROR,
                    message=(
                        "Specification taxonomy declares labels but no label/category field "
                        "could be resolved from taxonomy or schema."
                    ),
                    recommended_correction=(
                        "Specify taxonomy.label_field or use a schema with a label/category field."
                    ),
                    blocking=True,
                )
            )
            return findings, set(range(len(records)))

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
                if spec.name not in record:
                    if spec.required:
                        invalid_indices.add(idx)
                        findings.append(
                            ValidationFinding(
                                rule_id="SCHEMA_REQUIRED_FIELD_MISSING",
                                severity=FindingSeverity.ERROR,
                                record_id=rec_id,
                                field=spec.name,
                                message=f"Missing required field {spec.name!r}.",
                                recommended_correction=(
                                    f"Populate required field {spec.name!r}."
                                ),
                                blocking=True,
                            )
                        )
                    continue

                if record[spec.name] is None:
                    if not spec.nullable:
                        invalid_indices.add(idx)
                        findings.append(
                            ValidationFinding(
                                rule_id="SCHEMA_REQUIRED_FIELD_MISSING",
                                severity=FindingSeverity.ERROR,
                                record_id=rec_id,
                                field=spec.name,
                                message=f"Field {spec.name!r} cannot be null.",
                                recommended_correction=(
                                    f"Provide a non-null value for {spec.name!r}."
                                ),
                                blocking=True,
                            )
                        )
                    continue

                self._validate_field_value(
                    spec=spec,
                    value=record[spec.name],
                    field_path=spec.name,
                    rec_id=rec_id,
                    idx=idx,
                    findings=findings,
                    invalid_indices=invalid_indices,
                )

            if has_tax_labels and tax_field is not None:
                raw_tax_val = record.get(tax_field)
                norm_tax_val = str(raw_tax_val).strip() if raw_tax_val is not None else ""
                if not norm_tax_val or norm_tax_val not in tax_label_set:
                    invalid_indices.add(idx)
                    findings.append(
                        ValidationFinding(
                            rule_id="SCHEMA_TAXONOMY_LABEL",
                            severity=FindingSeverity.ERROR,
                            record_id=rec_id,
                            field=tax_field,
                            message=(
                                f"Field {tax_field!r} value {raw_tax_val!r} is not in "
                                f"specification taxonomy labels {tax_labels}."
                            ),
                            recommended_correction=(
                                f"Set {tax_field!r} to one of {tax_labels}."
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

