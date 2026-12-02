"""Centralized dataset schema discovery, loading, and Pydantic validation."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field, ValidationError

from app.registries.exceptions import SchemaNotFoundError, SchemaValidationError


class SchemaFieldSpec(BaseModel):
    """Single field specification inside a registered dataset schema."""

    name: str = Field(min_length=1)
    field_type: Literal["string", "integer", "number", "boolean", "array", "object"]
    required: bool = True
    nullable: bool = False
    description: str = ""
    min_length: int | None = Field(default=None, ge=0)
    allowed_values: list[str] | None = None
    properties: dict[str, SchemaFieldSpec] | None = None
    items: SchemaFieldSpec | None = None


SchemaFieldSpec.model_rebuild()


class DatasetSchemaDefinition(BaseModel):
    """Registered dataset schema definition."""

    schema_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    title: str
    description: str
    fields: list[SchemaFieldSpec] = Field(min_length=1)


class RecordValidationIssue(BaseModel):
    """Single structural validation finding for a record."""

    field: str | None = None
    severity: Literal["error", "warning"]
    message: str


class SchemaRegistry:
    """Discovers and validates registered dataset schemas without silent fallbacks."""

    def __init__(self, schemas_dir: Path) -> None:
        self._schemas_dir = schemas_dir.resolve()

    def load_schema(self, schema_id: str, version: str = "v1") -> DatasetSchemaDefinition:
        """Load and validate a specific schema version."""
        path = (self._schemas_dir / f"{schema_id}.{version}.json").resolve()
        try:
            path.relative_to(self._schemas_dir)
        except ValueError as exc:
            raise SchemaNotFoundError(
                f"Invalid schema identifier {schema_id!r} version {version!r}"
            ) from exc

        if not path.is_file():
            raise SchemaNotFoundError(
                f"Unknown schema {schema_id!r} version {version!r}"
            )

        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            schema = DatasetSchemaDefinition.model_validate(raw)
        except (json.JSONDecodeError, ValidationError) as exc:
            raise SchemaValidationError(
                f"Invalid schema definition in {path.name}: {exc}"
            ) from exc

        if schema.schema_id != schema_id or schema.version != version:
            raise SchemaValidationError(
                f"Schema file {path.name} metadata mismatch: "
                f"expected {schema_id}/{version}, got {schema.schema_id}/{schema.version}"
            )
        return schema

    def list_schemas(self) -> list[DatasetSchemaDefinition]:
        """List all valid registered schemas."""
        if not self._schemas_dir.is_dir():
            return []
        schemas: list[DatasetSchemaDefinition] = []
        for path in sorted(self._schemas_dir.glob("*.json")):
            raw = json.loads(path.read_text(encoding="utf-8"))
            schemas.append(DatasetSchemaDefinition.model_validate(raw))
        return schemas

    @staticmethod
    def _validate_spec_value(
        spec: SchemaFieldSpec,
        value: Any,
        field_path: str,
        issues: list[RecordValidationIssue],
    ) -> None:
        if not _matches_type(value, spec.field_type):
            issues.append(
                RecordValidationIssue(
                    field=field_path,
                    severity="error",
                    message=(
                        f"Field {field_path!r} expected type {spec.field_type}, "
                        f"got {type(value).__name__}"
                    ),
                )
            )
            return

        if (
            spec.field_type == "string"
            and isinstance(value, str)
            and spec.min_length is not None
            and len(value.strip()) < spec.min_length
        ):
            issues.append(
                RecordValidationIssue(
                    field=field_path,
                    severity="error",
                    message=(
                        f"Field {field_path!r} length {len(value.strip())} "
                        f"is below minimum {spec.min_length}"
                    ),
                )
            )

        if spec.allowed_values is not None and str(value) not in spec.allowed_values:
            issues.append(
                RecordValidationIssue(
                    field=field_path,
                    severity="error",
                    message=(
                        f"Field {field_path!r} value {value!r} not in allowed values "
                        f"{spec.allowed_values}"
                    ),
                )
            )

        if spec.field_type == "object" and spec.properties:
            for prop_name, prop_spec in spec.properties.items():
                prop_path = f"{field_path}.{prop_name}"
                if prop_name not in value:
                    if prop_spec.required:
                        issues.append(
                            RecordValidationIssue(
                                field=prop_path,
                                severity="error",
                                message=f"Missing required field {prop_path!r}",
                            )
                        )
                    continue
                prop_val = value[prop_name]
                if prop_val is None:
                    if not prop_spec.nullable:
                        issues.append(
                            RecordValidationIssue(
                                field=prop_path,
                                severity="error",
                                message=f"Field {prop_path!r} cannot be null",
                            )
                        )
                    continue
                SchemaRegistry._validate_spec_value(prop_spec, prop_val, prop_path, issues)

        if spec.field_type == "array" and spec.items is not None:
            for elem_idx, elem in enumerate(value):
                elem_path = f"{field_path}[{elem_idx}]"
                if elem is None:
                    if not spec.items.nullable:
                        issues.append(
                            RecordValidationIssue(
                                field=elem_path,
                                severity="error",
                                message=f"Array element {elem_path!r} cannot be null",
                            )
                        )
                    continue
                SchemaRegistry._validate_spec_value(spec.items, elem, elem_path, issues)

    @staticmethod
    def validate_record(
        schema: DatasetSchemaDefinition,
        record: dict[str, Any],
    ) -> list[RecordValidationIssue]:
        """Validate a single dataset record against a DatasetSchemaDefinition."""
        issues: list[RecordValidationIssue] = []
        for spec in schema.fields:
            if spec.name not in record:
                if spec.required:
                    issues.append(
                        RecordValidationIssue(
                            field=spec.name,
                            severity="error",
                            message=f"Missing required field {spec.name!r}",
                        )
                    )
                continue

            value = record[spec.name]
            if value is None:
                if not spec.nullable:
                    issues.append(
                        RecordValidationIssue(
                            field=spec.name,
                            severity="error",
                            message=f"Field {spec.name!r} cannot be null",
                        )
                    )
                continue

            SchemaRegistry._validate_spec_value(spec, value, spec.name, issues)
        return issues


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "string":
        return isinstance(value, str)
    if expected == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    if expected == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if expected == "boolean":
        return isinstance(value, bool)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    return False
