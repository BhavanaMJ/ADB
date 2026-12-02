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


def _build_inline_schema_definition(spec: DatasetSpecification) -> DatasetSchemaDefinition | None:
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
        target_cats = [c.strip() for c in request.target_categories if c.strip()]
        if not target_cats:
            target_cats = ["deficient_coverage"]

        schema_id = str((spec.schema_definition or {}).get("schema_id") or "")
        schema_version = str((spec.schema_definition or {}).get("schema_version") or "v1")
        inline_schema = _build_inline_schema_definition(spec)

        registered_schema: DatasetSchemaDefinition | None = None
        if schema_id and context.schema_registry is not None:
            try:
                registered_schema = context.schema_registry.load_schema(
                    schema_id, version=schema_version
                )
            except Exception:
                registered_schema = None
        active_schema = registered_schema or inline_schema

        preserved = [dict(r) for r in existing_records]
        accepted_new: list[dict[str, Any]] = []
        attempts_log: list[RegenerationAttemptRecord] = []
        total_rejected = 0

        batch_size = min(50, max(1, len(target_cats) * request.records_per_category))
        feedback = [
            f"Targeted regeneration reason: {request.reason}",
            f"Focus exclusively on deficient categories/areas: {', '.join(target_cats)}",
            f"Generate {request.records_per_category} valid, non-duplicate records per category.",
        ]

        for attempt_num in range(1, request.max_attempts + 1):
            synth_input = SynthesizerInput(
                dataset_name=spec.dataset_name,
                dataset_type=spec.dataset_type,
                description=spec.description,
                schema_id=schema_id or "qa_pair",
                schema_version=schema_version,
                batch_size=batch_size,
                revision_feedback=feedback,
            )
            result = await self._synthesizer.run(synth_input, context)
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

            # Never accept regenerated records without validation + deduplication
            valid_candidates: list[dict[str, Any]] = []
            rejected_this_attempt = 0
            if active_schema is not None:
                _val_findings, invalid_indices = SchemaValidator().validate(
                    active_schema, candidates
                )
                for idx, rec in enumerate(candidates):
                    if idx in invalid_indices:
                        rejected_this_attempt += 1
                    else:
                        valid_candidates.append(rec)
            else:
                for rec in candidates:
                    if isinstance(rec, dict) and any(
                        isinstance(v, str) and v.strip() for v in rec.values()
                    ):
                        valid_candidates.append(rec)
                    else:
                        rejected_this_attempt += 1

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
