"""Centralized dataset template discovery and compatibility validation."""

import json
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from app.registries.exceptions import TemplateCompatibilityError, TemplateNotFoundError
from app.registries.schema_registry import DatasetSchemaDefinition, SchemaRegistry


class DatasetTemplateMetadata(BaseModel):
    """Metadata describing a reusable dataset template."""

    template_id: str = Field(min_length=1)
    version: str = Field(min_length=1)
    name: str
    dataset_type: str
    description: str
    schema_id: str
    schema_version: str = "v1"
    default_taxonomy: dict[str, Any] = Field(default_factory=dict)
    default_quality_requirements: dict[str, Any] = Field(default_factory=dict)
    recommended_batch_size: int = Field(default=10, ge=1)


class DatasetTemplateWithSchema(BaseModel):
    """Template metadata paired with its resolved schema definition."""

    template: DatasetTemplateMetadata
    schema_def: DatasetSchemaDefinition


class TemplateRegistry:
    """Discovers dataset templates and validates compatibility with specifications."""

    def __init__(self, templates_dir: Path, schema_registry: SchemaRegistry) -> None:
        self._templates_dir = templates_dir.resolve()
        self._schemas = schema_registry

    def load_template(self, template_id: str) -> DatasetTemplateWithSchema:
        """Load a template and its associated registered schema."""
        path = (self._templates_dir / f"{template_id}.json").resolve()
        try:
            path.relative_to(self._templates_dir)
        except ValueError as exc:
            raise TemplateNotFoundError(f"Invalid template_id {template_id!r}") from exc

        if not path.is_file():
            raise TemplateNotFoundError(f"Dataset template {template_id!r} not found")

        raw = json.loads(path.read_text(encoding="utf-8"))
        template = DatasetTemplateMetadata.model_validate(raw)
        schema_def = self._schemas.load_schema(
            template.schema_id,
            version=template.schema_version,
        )
        return DatasetTemplateWithSchema(template=template, schema_def=schema_def)

    def list_templates(self) -> list[DatasetTemplateMetadata]:
        """Discover all dataset templates in dataset_templates/."""
        if not self._templates_dir.is_dir():
            return []
        templates: list[DatasetTemplateMetadata] = []
        for path in sorted(self._templates_dir.glob("*.json")):
            raw = json.loads(path.read_text(encoding="utf-8"))
            templates.append(DatasetTemplateMetadata.model_validate(raw))
        return templates

    def validate_compatibility(
        self,
        *,
        template_id: str,
        dataset_type: str,
    ) -> DatasetTemplateWithSchema:
        """Verify that a template matches the specification's dataset_type."""
        loaded = self.load_template(template_id)
        if loaded.template.dataset_type != dataset_type:
            raise TemplateCompatibilityError(
                f"Template {template_id!r} supports dataset_type="
                f"{loaded.template.dataset_type!r}, not {dataset_type!r}"
            )
        return loaded
