"""Tests for PromptRegistry, SchemaRegistry, and TemplateRegistry."""

from pathlib import Path

import pytest

from app.core.config import Settings
from app.registries import (
    PromptNotFoundError,
    PromptRegistry,
    PromptVariableError,
    SchemaNotFoundError,
    SchemaRegistry,
    TemplateCompatibilityError,
    TemplateNotFoundError,
    TemplateRegistry,
)


def test_prompt_registry_load_render_and_errors() -> None:
    """PromptRegistry loads all 8 agent prompts and validates required variables."""
    settings = Settings()
    registry = PromptRegistry(settings.resolved_prompts_dir)
    prompts = registry.list_prompts()
    assert len(prompts) == 8

    rendered = registry.render(
        "planner",
        version="v1",
        variables={
            "project_name": "Demo",
            "dataset_name": "DemoQA",
            "dataset_type": "qa-pairs",
            "description": "Test QA",
            "target_size": 100,
        },
    )
    assert rendered.version == "v1"
    assert "DemoQA" in rendered.user_prompt

    with pytest.raises(PromptVariableError):
        registry.render("planner", version="v1", variables={"project_name": "Demo"})

    with pytest.raises(PromptNotFoundError):
        registry.load_prompt("planner", version="v99")


def test_schema_and_template_registries(tmp_path: Path) -> None:
    """SchemaRegistry and TemplateRegistry validate records and compatibility."""
    settings = Settings()
    schemas = SchemaRegistry(settings.resolved_schemas_dir)
    templates = TemplateRegistry(settings.resolved_templates_dir, schemas)

    assert len(schemas.list_schemas()) >= 3
    assert len(templates.list_templates()) >= 3

    qa_schema = schemas.load_schema("qa-pairs", version="v1")
    issues = schemas.validate_record(
        qa_schema,
        {
            "record_id": "r1",
            "question": "What is Python?",
            "answer": "A programming language.",
            "category": "factual",
            "origin": "synthetic",
        },
    )
    assert issues == []

    bad_issues = schemas.validate_record(qa_schema, {"record_id": "r2", "question": "Hi"})
    assert len(bad_issues) >= 3

    loaded = templates.validate_compatibility(
        template_id="qa-pairs",
        dataset_type="qa-pairs",
    )
    assert loaded.schema_def.schema_id == "qa-pairs"

    with pytest.raises(SchemaNotFoundError):
        schemas.load_schema("nonexistent", version="v1")

    with pytest.raises(TemplateNotFoundError):
        templates.load_template("nonexistent")

    with pytest.raises(TemplateCompatibilityError):
        templates.validate_compatibility(
            template_id="qa-pairs",
            dataset_type="classification",
        )
