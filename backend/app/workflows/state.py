"""Typed LangGraph workflow state definition."""

from typing import Any, TypedDict


class WorkflowGraphState(TypedDict, total=False):
    """State passed across the eight-agent LangGraph dataset workflow."""

    workflow_run_id: str
    project_id: str
    project_slug: str
    project_name: str
    specification_id: str
    dataset_name: str
    dataset_type: str
    description: str
    target_size: int | None
    schema_id: str
    schema_version: str
    template_id: str | None
    configured_sources: list[str]
    acquired_sources: list[dict[str, Any]]
    provenance_summary: dict[str, Any] | None
    batch_size: int

    status: str
    current_stage: str | None
    revision_count: int
    max_revisions: int
    retry_count: int
    max_retries: int
    cancellation_requested: bool

    clarification_request: dict[str, Any] | None
    human_decision: dict[str, Any] | None

    plan: dict[str, Any] | None
    research: dict[str, Any] | None
    candidate_records: list[dict[str, Any]]
    curated_records: list[dict[str, Any]]
    deduplication_result: dict[str, Any] | None
    validation_result: dict[str, Any] | None
    review_result: dict[str, Any] | None
    benchmark_result: dict[str, Any] | None
    export_result: dict[str, Any] | None
    split_config: dict[str, Any] | None
    export_formats: list[str] | None

    warnings: list[str]
    errors: list[str]
    transitions: list[dict[str, Any]]
    resume_from_stage: str | None
