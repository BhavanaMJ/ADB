"""Pre-generation specification intelligence analyzer (read-only diagnostics)."""

from datetime import datetime, timezone
from typing import Any

from app.database.models.dataset_spec import DatasetSpecification
from app.intelligence.exceptions import UnsupportedModalityError
from app.intelligence.models import (
    IntelligenceFinding,
    ModalityScope,
    SpecDiagnosticReport,
)
from app.registries import DatasetSchemaDefinition

_UNSUPPORTED_MODALITIES = ("image", "audio", "video", "vision", "speech", "multimodal")
_TABULAR_HINTS = ("tabular", "table", "csv", "parquet_table", "structured_tabular")


def resolve_modality(
    dataset_type: str, schema_definition: dict[str, Any] | None = None
) -> ModalityScope:
    """Resolve Phase 8 modality scope ('text' or 'tabular') and reject unsupported ones."""
    dt = (dataset_type or "").strip().lower()
    if any(tok in dt for tok in _UNSUPPORTED_MODALITIES):
        raise UnsupportedModalityError(
            f"Dataset type {dataset_type!r} is outside Phase 8 scope (text and tabular only)."
        )
    if schema_definition:
        explicit = str(schema_definition.get("modality") or "").strip().lower()
        if any(tok in explicit for tok in _UNSUPPORTED_MODALITIES):
            raise UnsupportedModalityError(
                f"Schema modality {explicit!r} is outside Phase 8 scope (text and tabular only)."
            )
        if explicit in ("tabular", "table"):
            return "tabular"
        if explicit == "text":
            return "text"
    if any(tok in dt for tok in _TABULAR_HINTS):
        return "tabular"
    return "text"


def extract_expected_categories(spec: DatasetSpecification) -> list[str]:
    """Extract declared classes/intents/categories from specification taxonomy."""
    tax = spec.taxonomy or {}
    for key in ("classes", "intents", "labels", "categories"):
        val = tax.get(key)
        if isinstance(val, list):
            return [str(v).strip() for v in val if str(v).strip()]
    dist = tax.get("target_distribution")
    if isinstance(dist, dict):
        return [str(k).strip() for k in dist if str(k).strip()]
    return []


class SpecIntelligenceAnalyzer:
    """Inspects DatasetSpecification without modifying user-approved specifications."""

    def analyze(
        self,
        spec: DatasetSpecification,
        *,
        schema: DatasetSchemaDefinition | None = None,
    ) -> SpecDiagnosticReport:
        modality = resolve_modality(spec.dataset_type, spec.schema_definition)
        findings: list[IntelligenceFinding] = []
        recommendations: list[str] = []

        desc = (spec.description or "").strip()
        if len(desc) < 15:
            findings.append(
                IntelligenceFinding(
                    finding_id="spec_ambiguous_description",
                    category="specification",
                    severity="warning",
                    title="Brief or ambiguous dataset description",
                    description="Dataset description is shorter than 15 characters.",
                    evidence={"description_length": len(desc)},
                    affected_count=1,
                    recommended_action=(
                        "Provide domain context, expected record structure, and edge-case goals."
                    ),
                )
            )

        if spec.target_size is None or spec.target_size <= 0:
            findings.append(
                IntelligenceFinding(
                    finding_id="spec_missing_target_size",
                    category="specification",
                    severity="error",
                    title="Missing or non-positive target_size",
                    description="target_size must be a positive integer for coverage planning.",
                    evidence={"target_size": spec.target_size},
                    affected_count=1,
                    recommended_action="Set target_size to a positive integer.",
                )
            )

        schema_def = spec.schema_definition or {}
        declared_fields = schema_def.get("fields") or schema_def.get("columns") or []
        has_schema_ref = bool(schema_def.get("schema_id")) or schema is not None
        if not declared_fields and not has_schema_ref:
            findings.append(
                IntelligenceFinding(
                    finding_id="spec_missing_schema_fields",
                    category="specification",
                    severity="error",
                    title="Missing schema fields or schema reference",
                    description=(
                        "schema_definition has neither fields/columns nor a registered schema_id."
                    ),
                    evidence={"schema_definition_keys": sorted(schema_def.keys())},
                    affected_count=1,
                    recommended_action=(
                        "Define schema fields/columns or reference a registered schema_id."
                    ),
                )
            )

        expected_categories = extract_expected_categories(spec)
        dt_lower = (spec.dataset_type or "").lower()
        needs_taxonomy = any(
            k in dt_lower for k in ("classif", "intent", "sentiment", "topic", "label")
        )
        if not expected_categories:
            findings.append(
                IntelligenceFinding(
                    finding_id="spec_missing_taxonomy",
                    category="specification",
                    severity="error" if needs_taxonomy else "warning",
                    title="No classes, intents, or categories declared in taxonomy",
                    description=(
                        "Taxonomy does not declare classes, intents, labels, or categories."
                    ),
                    evidence={"dataset_type": spec.dataset_type},
                    affected_count=1,
                    recommended_action=(
                        "Add taxonomy.classes or taxonomy.intents for measured coverage checks."
                    ),
                )
            )

        # Target distribution consistency checks
        tax = spec.taxonomy or {}
        target_dist = tax.get("target_distribution")
        if isinstance(target_dist, dict) and target_dist:
            total_weight = 0.0
            for cat_name, raw_weight in target_dist.items():
                try:
                    w = float(raw_weight)
                except (TypeError, ValueError):
                    findings.append(
                        IntelligenceFinding(
                            finding_id=f"spec_invalid_dist_weight_{cat_name}",
                            category="specification",
                            severity="error",
                            title=f"Non-numeric target distribution weight for {cat_name!r}",
                            description="Target distribution weights must be numeric.",
                            evidence={"category": cat_name, "weight": raw_weight},
                            affected_count=1,
                            recommended_action="Use numeric proportions summing to 1.0.",
                        )
                    )
                    continue
                if w < 0 or w > 1:
                    findings.append(
                        IntelligenceFinding(
                            finding_id=f"spec_out_of_bounds_dist_{cat_name}",
                            category="specification",
                            severity="error",
                            title=f"Target distribution weight out of [0, 1] for {cat_name!r}",
                            description=f"Weight {w} must be between 0.0 and 1.0.",
                            evidence={"category": cat_name, "weight": w},
                            affected_count=1,
                            recommended_action="Set each class weight between 0.0 and 1.0.",
                        )
                    )
                total_weight += w
            if abs(total_weight - 1.0) > 0.02:
                findings.append(
                    IntelligenceFinding(
                        finding_id="spec_target_distribution_sum_mismatch",
                        category="specification",
                        severity="error",
                        title="Target distribution weights do not sum to 1.0",
                        description=f"Target distribution weights sum to {total_weight:.4f}.",
                        evidence={"sum": round(total_weight, 4)},
                        affected_count=len(target_dist),
                        recommended_action="Normalize target_distribution weights to sum to 1.0.",
                    )
                )
            declared_set = set(expected_categories)
            for cat_name in target_dist:
                if declared_set and str(cat_name).strip() not in declared_set:
                    findings.append(
                        IntelligenceFinding(
                            finding_id=f"spec_undeclared_dist_category_{cat_name}",
                            category="specification",
                            severity="warning",
                            title=f"Distribution references undeclared category {cat_name!r}",
                            description=(
                                "Category appears in target_distribution but not taxonomy list."
                            ),
                            evidence={"category": cat_name},
                            affected_count=1,
                            recommended_action=(
                                "Align taxonomy classes/intents with target_distribution keys."
                            ),
                        )
                    )

        # Contradictory range / length constraints in schema_definition or quality_requirements
        self._check_constraint_contradictions(schema_def, spec.quality_requirements or {}, findings)

        # Acceptance criteria vs target_size contradiction
        acc = spec.acceptance_criteria or {}
        min_records = acc.get("min_records")
        if (
            isinstance(min_records, (int, float))
            and spec.target_size is not None
            and spec.target_size > 0
            and min_records > spec.target_size
        ):
            findings.append(
                IntelligenceFinding(
                    finding_id="spec_contradictory_min_records",
                    category="specification",
                    severity="error",
                    title="acceptance_criteria.min_records exceeds target_size",
                    description=(
                        f"min_records ({min_records}) cannot be satisfied when target_size is "
                        f"{spec.target_size}."
                    ),
                    evidence={"min_records": min_records, "target_size": spec.target_size},
                    affected_count=1,
                    recommended_action=(
                        "Increase target_size or lower acceptance_criteria.min_records."
                    ),
                )
            )

        if modality == "text" and not (spec.language_requirements or {}):
            findings.append(
                IntelligenceFinding(
                    finding_id="spec_missing_language_requirements",
                    category="specification",
                    severity="info",
                    title="No language_requirements specified for text dataset",
                    description="Language, tone, or script constraints are not declared.",
                    evidence={},
                    affected_count=0,
                    recommended_action=(
                        "Specify language_requirements (e.g. primary_language) if needed."
                    ),
                )
            )

        error_count = sum(1 for f in findings if f.severity == "error")
        warning_count = sum(1 for f in findings if f.severity == "warning")
        info_count = sum(1 for f in findings if f.severity == "info")
        for f in findings:
            if f.recommended_action not in recommendations:
                recommendations.append(f.recommended_action)

        return SpecDiagnosticReport(
            specification_id=str(spec.id),
            dataset_name=spec.dataset_name,
            dataset_type=spec.dataset_type,
            modality=modality,
            valid_for_generation=error_count == 0,
            error_count=error_count,
            warning_count=warning_count,
            info_count=info_count,
            findings=findings,
            recommendations=recommendations,
            analyzed_at=datetime.now(timezone.utc).isoformat(),
        )

    @staticmethod
    def _check_constraint_contradictions(
        schema_def: dict[str, Any],
        quality_req: dict[str, Any],
        findings: list[IntelligenceFinding],
    ) -> None:
        fields = schema_def.get("fields") or schema_def.get("columns") or []
        if isinstance(fields, list):
            for field in fields:
                if not isinstance(field, dict):
                    continue
                fname = str(field.get("name") or "unknown")
                min_len = field.get("min_length")
                max_len = field.get("max_length")
                if (
                    isinstance(min_len, (int, float))
                    and isinstance(max_len, (int, float))
                    and min_len > max_len
                ):
                    findings.append(
                        IntelligenceFinding(
                            finding_id=f"spec_contradictory_length_{fname}",
                            category="specification",
                            severity="error",
                            title=f"Contradictory length bounds on field {fname!r}",
                            description=f"min_length ({min_len}) > max_length ({max_len}).",
                            evidence={"field": fname, "min_length": min_len, "max_length": max_len},
                            affected_count=1,
                            recommended_action=f"Ensure min_length <= max_length for {fname!r}.",
                        )
                    )
                min_v = field.get("min_value", field.get("min"))
                max_v = field.get("max_value", field.get("max"))
                if (
                    isinstance(min_v, (int, float))
                    and isinstance(max_v, (int, float))
                    and min_v > max_v
                ):
                    findings.append(
                        IntelligenceFinding(
                            finding_id=f"spec_contradictory_range_{fname}",
                            category="specification",
                            severity="error",
                            title=f"Contradictory numeric bounds on field {fname!r}",
                            description=f"min ({min_v}) > max ({max_v}).",
                            evidence={"field": fname, "min": min_v, "max": max_v},
                            affected_count=1,
                            recommended_action=f"Ensure min <= max for {fname!r}.",
                        )
                    )
        q_min_len = quality_req.get("min_length")
        q_max_len = quality_req.get("max_length")
        if (
            isinstance(q_min_len, (int, float))
            and isinstance(q_max_len, (int, float))
            and q_min_len > q_max_len
        ):
            findings.append(
                IntelligenceFinding(
                    finding_id="spec_contradictory_quality_length",
                    category="specification",
                    severity="error",
                    title="Contradictory quality_requirements length bounds",
                    description=f"min_length ({q_min_len}) > max_length ({q_max_len}).",
                    evidence={"min_length": q_min_len, "max_length": q_max_len},
                    affected_count=1,
                    recommended_action="Ensure quality_requirements.min_length <= max_length.",
                )
            )
