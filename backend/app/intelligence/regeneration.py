"""Quality-driven bounded targeted regeneration reusing SynthesizerAgent and validators."""

import uuid
from datetime import datetime, timezone
from typing import Any

from app.agents.base import AgentExecutionContext, AgentExecutionStatus
from app.agents.synthesizer.agent import SynthesizerAgent, SynthesizerInput
from app.database.models.dataset_spec import DatasetSpecification
from app.intelligence.models import (
    RegenerationAttemptRecord,
    RegenerationOutcome,
    TargetedRegenerationRequest,
)
from app.registries import DatasetSchemaDefinition, SchemaFieldSpec
from app.validators.duplicate_detector import DuplicateDetector
from app.validators.models import DeduplicationConfig
from app.validators.schema_validator import SchemaValidator

_CATEGORY_FIELD_CANDIDATES = (
    "label",
    "intent",
    "category",
    "class",
    "topic",
    "target",
    "segment",
)


def resolve_category_field(
    spec: DatasetSpecification,
    schema: DatasetSchemaDefinition,
) -> str | None:
    """Resolve the category/label field from specification taxonomy or schema fields."""
    tax = spec.taxonomy or {}
    for key in ("label_field", "category_field"):
        val = tax.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    for field in schema.fields:
        if field.name in _CATEGORY_FIELD_CANDIDATES:
            return field.name
    return None


_resolve_category_field = resolve_category_field


def build_inline_schema_definition(spec: DatasetSpecification) -> DatasetSchemaDefinition | None:
    schema_def = spec.schema_definition or {}
    raw_fields = schema_def.get("fields") or schema_def.get("columns")
    if not isinstance(raw_fields, list) or not raw_fields:
        return None
    specs: list[SchemaFieldSpec] = []
    for f in raw_fields:
        if not isinstance(f, dict) or not f.get("name"):
            continue
        raw_type = str(f.get("field_type") or f.get("type") or "string").lower()
        mapped_type = (
            raw_type
            if raw_type in ("string", "integer", "number", "boolean", "array", "object")
            else "string"
        )
        specs.append(
            SchemaFieldSpec(
                name=str(f["name"]),
                field_type=mapped_type,  # type: ignore[arg-type]
                required=bool(f.get("required", True)),
                nullable=bool(f.get("nullable", False)),
                description=str(f.get("description") or ""),
                min_length=f.get("min_length") if isinstance(f.get("min_length"), int) else None,
                allowed_values=f.get("allowed_values")
                if isinstance(f.get("allowed_values"), list)
                else None,
            )
        )
    if not specs:
        return None
    return DatasetSchemaDefinition(
        schema_id=str(schema_def.get("schema_id") or f"inline-{spec.id}"),
        version=str(schema_def.get("schema_version") or "v1"),
        title=spec.dataset_name,
        description=spec.description or spec.dataset_name,
        fields=specs,
    )


class TargetedRegenerator:
    """Executes bounded targeted regeneration while preserving existing accepted records."""

    def __init__(
        self,
        *,
        synthesizer: SynthesizerAgent | None = None,
        duplicate_detector: DuplicateDetector | None = None,
    ) -> None:
        self._synthesizer = synthesizer or SynthesizerAgent()
        self._dedup = duplicate_detector or DuplicateDetector()

    async def regenerate(
        self,
        *,
        spec: DatasetSpecification,
        existing_records: list[dict[str, Any]],
        request: TargetedRegenerationRequest,
        context: AgentExecutionContext,
    ) -> tuple[list[dict[str, Any]], RegenerationOutcome]:
        """Regenerate deficient categories with bounded attempts and strict validation."""
        regen_id = str(uuid.uuid4())
        explicit_target_cats = [c.strip() for c in request.target_categories if c.strip()]
        target_cats = explicit_target_cats or ["deficient_coverage"]
        target_set = set(explicit_target_cats)

        schema_id = str((spec.schema_definition or {}).get("schema_id") or "").strip()
        schema_version = str((spec.schema_definition or {}).get("schema_version") or "v1")
        inline_schema = build_inline_schema_definition(spec)

        registered_schema: DatasetSchemaDefinition | None = None
        schema_error: str | None = None
        if schema_id:
            if context.schema_registry is None:
                schema_error = "SchemaRegistry is required to resolve registered schema_id."
            else:
                try:
                    registered_schema = context.schema_registry.load_schema(
                        schema_id, version=schema_version
                    )
                except Exception as exc:
                    schema_error = (
                        f"Failed to resolve schema {schema_id!r} ({schema_version}): {exc}"
                    )

        active_schema: DatasetSchemaDefinition | None = (
            registered_schema if schema_id else inline_schema
        )
        preserved = [dict(r) for r in existing_records]

        if schema_error is not None or active_schema is None:
            err = schema_error or "No valid registered or inline schema found for validation."
            return preserved, RegenerationOutcome(
                regeneration_id=regen_id,
                reason=request.reason,
                target_categories=target_cats,
                max_attempts=request.max_attempts,
                attempts_executed=1,
                existing_accepted_preserved=len(preserved),
                newly_accepted_count=0,
                total_rejected_count=0,
                resulting_record_count=len(preserved),
                status="failed",
                attempts=[
                    RegenerationAttemptRecord(
                        attempt=1,
                        target_categories=target_cats,
                        generated_count=0,
                        validated_accepted_count=0,
                        rejected_count=0,
                        status="failed",
                        error=err,
                    )
                ],
                executed_at=datetime.now(timezone.utc).isoformat(),
            )

        category_field = _resolve_category_field(spec, active_schema)
        if explicit_target_cats and category_field is None:
            err = "Cannot identify category/label field from specification or schema."
            return preserved, RegenerationOutcome(
                regeneration_id=regen_id,
                reason=request.reason,
                target_categories=target_cats,
                max_attempts=request.max_attempts,
                attempts_executed=1,
                existing_accepted_preserved=len(preserved),
                newly_accepted_count=0,
                total_rejected_count=0,
                resulting_record_count=len(preserved),
                status="failed",
                attempts=[
                    RegenerationAttemptRecord(
                        attempt=1,
                        target_categories=target_cats,
                        generated_count=0,
                        validated_accepted_count=0,
                        rejected_count=0,
                        status="failed",
                        error=err,
                    )
                ],
                executed_at=datetime.now(timezone.utc).isoformat(),
            )

        accepted_new: list[dict[str, Any]] = []
        attempts_log: list[RegenerationAttemptRecord] = []
        total_rejected = 0

        batch_size = min(50, max(1, len(target_cats) * request.records_per_category))
        feedback = [
            f"Targeted regeneration reason: {request.reason}",
            f"Focus exclusively on deficient categories/areas: {', '.join(target_cats)}",
            f"Generate {request.records_per_category} valid, non-duplicate records per category.",
        ]

        resolved_schema: DatasetSchemaDefinition = active_schema
        synth_context = context
        if registered_schema is None and context.schema_registry is not None:
            orig_registry = context.schema_registry

            class _InlineSchemaRegistryProxy:
                def load_schema(self, sid: str, version: str = "v1") -> DatasetSchemaDefinition:
                    if sid == resolved_schema.schema_id:
                        return resolved_schema
                    return orig_registry.load_schema(sid, version=version)

            synth_context = AgentExecutionContext(
                model_router=context.model_router,
                prompt_registry=context.prompt_registry,
                schema_registry=_InlineSchemaRegistryProxy(),  # type: ignore[arg-type]
                template_registry=context.template_registry,
                storage_service=context.storage_service,
            )

        for attempt_num in range(1, request.max_attempts + 1):
            synth_input = SynthesizerInput(
                dataset_name=spec.dataset_name,
                dataset_type=spec.dataset_type,
                description=spec.description,
                schema_id=active_schema.schema_id,
                schema_version=active_schema.version,
                batch_size=batch_size,
                revision_feedback=feedback,
            )
            result = await self._synthesizer.run(synth_input, synth_context)
            if result.status == AgentExecutionStatus.FAILED or result.output is None:
                err_msg = "; ".join(result.errors) or "Synthesizer failed."
                attempts_log.append(
                    RegenerationAttemptRecord(
                        attempt=attempt_num,
                        target_categories=target_cats,
                        generated_count=0,
                        validated_accepted_count=0,
                        rejected_count=0,
                        status="failed",
                        error=err_msg,
                    )
                )
                continue

            candidates = list(result.output.records)
            if not candidates:
                attempts_log.append(
                    RegenerationAttemptRecord(
                        attempt=attempt_num,
                        target_categories=target_cats,
                        generated_count=0,
                        validated_accepted_count=0,
                        rejected_count=0,
                        status="failed",
                        error="Synthesizer returned 0 candidate records.",
                    )
                )
                continue

            # Fail-closed schema validation + target-category enforcement + deduplication
            valid_candidates: list[dict[str, Any]] = []
            rejected_this_attempt = 0
            _val_findings, invalid_indices = SchemaValidator().validate(active_schema, candidates)
            for idx, rec in enumerate(candidates):
                if idx in invalid_indices:
                    rejected_this_attempt += 1
                    continue
                if explicit_target_cats and category_field is not None:
                    raw_cat = rec.get(category_field)
                    cat_val = str(raw_cat).strip() if raw_cat is not None else ""
                    if not cat_val or cat_val not in target_set:
                        rejected_this_attempt += 1
                        continue
                valid_candidates.append(rec)

            # Deduplicate against existing preserved + already accepted_new
            combined_before = preserved + accepted_new
            dedup_report = self._dedup.run(
                combined_before + valid_candidates,
                config=DeduplicationConfig(enabled=True, normalize_text=True, case_sensitive=False),
            )
            newly_unique = dedup_report.accepted_records[len(combined_before) :]
            dedup_rejected = len(valid_candidates) - len(newly_unique)
            rejected_this_attempt += max(0, dedup_rejected)
            total_rejected += rejected_this_attempt
            accepted_new.extend(newly_unique)

            attempts_log.append(
                RegenerationAttemptRecord(
                    attempt=attempt_num,
                    target_categories=target_cats,
                    generated_count=len(candidates),
                    validated_accepted_count=len(newly_unique),
                    rejected_count=rejected_this_attempt,
                    status="succeeded"
                    if newly_unique and rejected_this_attempt == 0
                    else ("partial" if newly_unique else "failed"),
                )
            )
            if len(accepted_new) >= batch_size:
                break

        if accepted_new and all(a.status == "succeeded" for a in attempts_log):
            overall_status = "succeeded"
        elif accepted_new:
            overall_status = "partial"
        else:
            overall_status = "failed"

        final_records = preserved + accepted_new
        outcome = RegenerationOutcome(
            regeneration_id=regen_id,
            reason=request.reason,
            target_categories=target_cats,
            max_attempts=request.max_attempts,
            attempts_executed=len(attempts_log),
            existing_accepted_preserved=len(preserved),
            newly_accepted_count=len(accepted_new),
            total_rejected_count=total_rejected,
            resulting_record_count=len(final_records),
            status=overall_status,  # type: ignore[arg-type]
            attempts=attempts_log,
            executed_at=datetime.now(timezone.utc).isoformat(),
        )
        return final_records, outcome
