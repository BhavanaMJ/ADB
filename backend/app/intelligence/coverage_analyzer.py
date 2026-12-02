"""Coverage and diversity analyzer comparing observed records to specification."""

from collections import Counter
from typing import Any

from app.database.models.dataset_spec import DatasetSpecification
from app.intelligence.models import (
    CategoryCoverageItem,
    CoverageAnalysis,
    IntelligenceFinding,
    ModalityScope,
)
from app.intelligence.spec_analyzer import extract_expected_categories
from app.intelligence.text_analyzer import detect_text_and_label_fields


class CoverageAnalyzer:
    """Evaluates measured category/attribute coverage and heuristic edge-case coverage."""

    def analyze(
        self,
        records: list[dict[str, Any]],
        *,
        spec: DatasetSpecification,
        modality: ModalityScope,
        edge_case_counts: dict[str, int] | None = None,
    ) -> tuple[CoverageAnalysis, list[IntelligenceFinding]]:
        findings: list[IntelligenceFinding] = []
        observed_size = len(records)
        target_size = spec.target_size
        size_completion_ratio = (
            round(observed_size / target_size, 4)
            if target_size is not None and target_size > 0
            else None
        )

        if target_size is not None and target_size > 0 and observed_size < target_size:
            findings.append(
                IntelligenceFinding(
                    finding_id="coverage_below_target_size",
                    category="coverage",
                    severity="warning",
                    title="Dataset record count is below target_size",
                    description=f"Observed {observed_size} records vs target_size {target_size}.",
                    evidence={"observed_size": observed_size, "target_size": target_size},
                    affected_count=target_size - observed_size,
                    recommended_action="Generate additional records to meet target_size.",
                    measurement_type="measured",
                )
            )

        # Missing declared attributes
        schema_def = spec.schema_definition or {}
        declared_fields = schema_def.get("fields") or schema_def.get("columns") or []
        declared_names = [
            str(f["name"]) for f in declared_fields if isinstance(f, dict) and f.get("name")
        ]
        observed_keys = {k for r in records for k in r}
        missing_attributes = [name for name in declared_names if name not in observed_keys]
        if missing_attributes and records:
            findings.append(
                IntelligenceFinding(
                    finding_id="coverage_missing_attributes",
                    category="coverage",
                    severity="error",
                    title="Declared schema attributes missing from dataset records",
                    description=f"Attributes never populated: {', '.join(missing_attributes)}.",
                    evidence={"missing_attributes": missing_attributes},
                    affected_count=len(missing_attributes),
                    recommended_action=(
                        "Regenerate records including all required schema attributes."
                    ),
                    measurement_type="measured",
                )
            )

        # Category / class / intent coverage
        expected_categories = extract_expected_categories(spec)
        _, label_field = detect_text_and_label_fields(records, spec)
        if modality == "tabular" and label_field is None and declared_names:
            for col in declared_names:
                if col in ("label", "category", "class", "target", "segment"):
                    label_field = col
                    break

        observed_counts: Counter[str] = Counter()
        if label_field is not None:
            for r in records:
                val = r.get(label_field)
                if val is not None and str(val).strip():
                    observed_counts[str(val).strip()] += 1

        tax = spec.taxonomy or {}
        target_dist = tax.get("target_distribution")

        breakdown: list[CategoryCoverageItem] = []
        missing_categories: list[str] = []
        underrepresented: list[str] = []
        overrepresented: list[str] = []

        all_cats = list(dict.fromkeys(expected_categories + sorted(observed_counts.keys())))
        num_expected = len(expected_categories)
        for cat in all_cats:
            obs_c = observed_counts.get(cat, 0)
            obs_ratio = round(obs_c / observed_size, 4) if observed_size > 0 else 0.0
            exp_ratio: float | None = None
            exp_count: int | None = None
            if cat in expected_categories:
                if isinstance(target_dist, dict) and cat in target_dist:
                    try:
                        exp_ratio = float(target_dist[cat])
                    except (TypeError, ValueError):
                        exp_ratio = None
                elif num_expected > 0:
                    exp_ratio = round(1.0 / num_expected, 4)
                if exp_ratio is not None and target_size:
                    exp_count = max(1, round(exp_ratio * target_size))

            if cat in expected_categories and obs_c == 0:
                status_val = "missing"
                missing_categories.append(cat)
            elif cat not in expected_categories and expected_categories:
                status_val = "unexpected"
            elif exp_ratio is not None and observed_size > 0:
                if obs_ratio < exp_ratio * 0.5:
                    status_val = "underrepresented"
                    underrepresented.append(cat)
                elif obs_ratio > exp_ratio * 1.5 and num_expected >= 2:
                    status_val = "overrepresented"
                    overrepresented.append(cat)
                else:
                    status_val = "balanced"
            else:
                status_val = "balanced"

            breakdown.append(
                CategoryCoverageItem(
                    name=cat,
                    expected_count=exp_count,
                    expected_ratio=exp_ratio,
                    observed_count=obs_c,
                    observed_ratio=obs_ratio,
                    status=status_val,  # type: ignore[arg-type]
                )
            )

        if missing_categories:
            findings.append(
                IntelligenceFinding(
                    finding_id="coverage_missing_categories",
                    category="coverage",
                    severity="error",
                    title="Expected taxonomy categories have zero records",
                    description=f"Missing categories: {', '.join(missing_categories)}.",
                    evidence={"missing_categories": missing_categories},
                    affected_count=len(missing_categories),
                    recommended_action=(
                        "Target regeneration for missing categories: "
                        f"{', '.join(missing_categories)}."
                    ),
                    measurement_type="measured",
                )
            )

        if underrepresented:
            findings.append(
                IntelligenceFinding(
                    finding_id="coverage_underrepresented_categories",
                    category="coverage",
                    severity="warning",
                    title="Underrepresented taxonomy categories detected",
                    description=f"Underrepresented: {', '.join(underrepresented)}.",
                    evidence={
                        "underrepresented_categories": underrepresented,
                        "observed_counts": dict(observed_counts),
                    },
                    affected_count=len(underrepresented),
                    recommended_action=(
                        f"Generate additional records for: {', '.join(underrepresented)}."
                    ),
                    measurement_type="measured",
                )
            )

        if overrepresented:
            findings.append(
                IntelligenceFinding(
                    finding_id="coverage_overrepresented_categories",
                    category="coverage",
                    severity="info",
                    title="Overrepresented taxonomy categories detected",
                    description=f"Overrepresented: {', '.join(overrepresented)}.",
                    evidence={"overrepresented_categories": overrepresented},
                    affected_count=len(overrepresented),
                    recommended_action=(
                        "Rebalance future batches away from overrepresented classes."
                    ),
                    measurement_type="measured",
                )
            )

        measured_cov: float | None = None
        if expected_categories:
            covered = sum(1 for c in expected_categories if observed_counts.get(c, 0) > 0)
            measured_cov = round(covered / len(expected_categories), 4)

        analysis = CoverageAnalysis(
            target_size=target_size,
            observed_size=observed_size,
            size_completion_ratio=size_completion_ratio,
            expected_categories=expected_categories,
            missing_categories=missing_categories,
            underrepresented_categories=underrepresented,
            overrepresented_categories=overrepresented,
            missing_attributes=missing_attributes,
            category_breakdown=breakdown,
            measured_coverage_ratio=measured_cov,
            heuristic_edge_case_coverage=dict(edge_case_counts or {}),
        )
        return analysis, findings
