"""Deterministic tabular dataset intelligence analyzer (non-destructive)."""

import hashlib
import json
import math
from collections import Counter
from typing import Any

from app.benchmarking.split_generator import LeakageDetector
from app.database.models.dataset_spec import DatasetSpecification
from app.intelligence.models import (
    IntelligenceFinding,
    NumericColumnStats,
    TabularIntelligenceSummary,
)


def _is_null(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def _matches_type(value: Any, expected: str) -> bool:
    exp = expected.lower()
    if exp in ("integer", "int"):
        return isinstance(value, int) and not isinstance(value, bool)
    if exp in ("number", "float", "numeric"):
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if exp in ("boolean", "bool"):
        return isinstance(value, bool)
    if exp in ("string", "str", "text", "categorical"):
        return isinstance(value, str)
    return True


def _quantile(sorted_vals: list[float], q: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    pos = (len(sorted_vals) - 1) * q
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return sorted_vals[lo]
    return sorted_vals[lo] + (sorted_vals[hi] - sorted_vals[lo]) * (pos - lo)


def _pearson(xs: list[float], ys: list[float]) -> float | None:
    if len(xs) < 3 or len(xs) != len(ys):
        return None
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys, strict=True))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0.0 or dy == 0.0:
        return None
    return num / (dx * dy)


class TabularIntelligenceAnalyzer:
    """Analyzes tabular datasets without modifying or deleting user rows/outliers."""

    def analyze(
        self,
        records: list[dict[str, Any]],
        *,
        spec: DatasetSpecification | None = None,
    ) -> tuple[TabularIntelligenceSummary, list[IntelligenceFinding], dict[str, Any]]:
        findings: list[IntelligenceFinding] = []
        schema_def = (spec.schema_definition if spec else None) or {}
        declared_specs = schema_def.get("fields") or schema_def.get("columns") or []
        spec_by_col: dict[str, dict[str, Any]] = {}
        key_column: str | None = None
        if isinstance(declared_specs, list):
            for f in declared_specs:
                if isinstance(f, dict) and f.get("name"):
                    cname = str(f["name"])
                    spec_by_col[cname] = f
                    if f.get("unique") or f.get("primary_key"):
                        key_column = key_column or cname

        observed_cols: list[str] = []
        for col in spec_by_col:
            observed_cols.append(col)
        for r in records:
            for k in r:
                if k not in observed_cols:
                    observed_cols.append(k)

        if key_column is None:
            for candidate in ("id", "record_id", "key"):
                if candidate in observed_cols:
                    key_column = candidate
                    break

        row_count = len(records)
        schema_mismatch_count = 0
        null_counts: dict[str, int] = {c: 0 for c in observed_cols}
        type_violations: dict[str, int] = {}
        range_violations: dict[str, int] = {}
        col_values: dict[str, list[Any]] = {c: [] for c in observed_cols}

        # Row-level schema, null, type, range, and duplicate checks
        row_hashes: Counter[str] = Counter()
        key_counts: Counter[str] = Counter()
        for r in records:
            missing_req = [
                c for c, meta in spec_by_col.items() if meta.get("required", True) and c not in r
            ]
            extra_cols = [c for c in r if spec_by_col and c not in spec_by_col and c != "split"]
            if missing_req or extra_cols:
                schema_mismatch_count += 1

            canonical = json.dumps(r, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            row_hashes[hashlib.sha256(canonical.encode("utf-8")).hexdigest()] += 1

            if key_column and key_column in r and not _is_null(r[key_column]):
                key_counts[str(r[key_column])] += 1

            for col in observed_cols:
                val = r.get(col)
                if _is_null(val):
                    null_counts[col] += 1
                    continue
                col_values[col].append(val)
                meta = spec_by_col.get(col)
                if meta:
                    expected_type = str(meta.get("field_type") or meta.get("type") or "")
                    if expected_type and not _matches_type(val, expected_type):
                        type_violations[col] = type_violations.get(col, 0) + 1
                    elif isinstance(val, (int, float)) and not isinstance(val, bool):
                        min_v = meta.get("min_value", meta.get("min"))
                        max_v = meta.get("max_value", meta.get("max"))
                        if (isinstance(min_v, (int, float)) and val < min_v) or (
                            isinstance(max_v, (int, float)) and val > max_v
                        ):
                            range_violations[col] = range_violations.get(col, 0) + 1
                    allowed = meta.get("allowed_values")
                    if (
                        isinstance(allowed, list)
                        and allowed
                        and str(val) not in [str(a) for a in allowed]
                    ):
                        type_violations[col] = type_violations.get(col, 0) + 1

        duplicate_row_count = sum(c - 1 for c in row_hashes.values() if c > 1)
        duplicate_key_count = sum(c - 1 for c in key_counts.values() if c > 1)
        null_rates = {
            c: round(null_counts[c] / row_count, 4) if row_count > 0 else 0.0 for c in observed_cols
        }

        if schema_mismatch_count > 0:
            findings.append(
                IntelligenceFinding(
                    finding_id="tabular_schema_mismatch",
                    category="schema",
                    severity="error",
                    title="Tabular schema/column consistency violations",
                    description=(
                        f"{schema_mismatch_count} rows have missing required or unexpected columns."
                    ),
                    evidence={"schema_mismatch_count": schema_mismatch_count},
                    affected_count=schema_mismatch_count,
                    recommended_action="Align row columns with schema_definition.",
                    measurement_type="measured",
                )
            )

        high_null_cols = {c: rate for c, rate in null_rates.items() if rate > 0.0}
        if high_null_cols:
            worst_rate = max(high_null_cols.values())
            findings.append(
                IntelligenceFinding(
                    finding_id="tabular_missing_values",
                    category="completeness",
                    severity="warning" if worst_rate < 0.3 else "error",
                    title="Missing/null values detected in tabular columns",
                    description=f"{len(high_null_cols)} columns contain null or empty values.",
                    evidence={
                        "null_counts": {c: null_counts[c] for c in high_null_cols},
                        "null_rates": high_null_cols,
                    },
                    affected_count=sum(null_counts[c] for c in high_null_cols),
                    recommended_action=(
                        "Impute, regenerate, or validate nullable column expectations."
                    ),
                    measurement_type="measured",
                )
            )

        if type_violations:
            findings.append(
                IntelligenceFinding(
                    finding_id="tabular_type_or_enum_violations",
                    category="validation",
                    severity="error",
                    title="Column data-type or allowed-value violations",
                    description=(
                        f"Type/format violations in columns: {', '.join(sorted(type_violations))}."
                    ),
                    evidence={"type_violation_counts": type_violations},
                    affected_count=sum(type_violations.values()),
                    recommended_action=(
                        "Correct or regenerate rows failing column type/allowed_values."
                    ),
                    measurement_type="measured",
                )
            )

        if range_violations:
            findings.append(
                IntelligenceFinding(
                    finding_id="tabular_range_violations",
                    category="validation",
                    severity="error",
                    title="Numeric range constraint violations",
                    description=(
                        f"Out-of-range values in columns: {', '.join(sorted(range_violations))}."
                    ),
                    evidence={"range_violation_counts": range_violations},
                    affected_count=sum(range_violations.values()),
                    recommended_action="Clamp or regenerate rows violating min/max bounds.",
                    measurement_type="measured",
                )
            )

        if duplicate_row_count > 0 or duplicate_key_count > 0:
            findings.append(
                IntelligenceFinding(
                    finding_id="tabular_duplicates",
                    category="duplicates",
                    severity="warning",
                    title="Duplicate rows or duplicate keys detected",
                    description=(
                        f"Found {duplicate_row_count} duplicate rows and "
                        f"{duplicate_key_count} duplicate keys ({key_column or 'none'})."
                    ),
                    evidence={
                        "duplicate_row_count": duplicate_row_count,
                        "duplicate_key_count": duplicate_key_count,
                        "key_column": key_column,
                    },
                    affected_count=max(duplicate_row_count, duplicate_key_count),
                    recommended_action="Remove or regenerate duplicate rows/keys.",
                    measurement_type="measured",
                )
            )

        # Categorical distributions, constant/low-information, numeric stats + IQR outliers
        categorical_distributions: dict[str, dict[str, int]] = {}
        numeric_stats: list[NumericColumnStats] = []
        numeric_col_series: dict[str, list[float]] = {}
        constant_columns: list[str] = []
        low_info_columns: list[str] = []

        for col in observed_cols:
            vals = col_values[col]
            if not vals:
                continue
            is_num_col = all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals)
            if is_num_col:
                nums = [float(v) for v in vals]
                numeric_col_series[col] = nums
                s_nums = sorted(nums)
                mean_v = sum(nums) / len(nums)
                var_v = sum((x - mean_v) ** 2 for x in nums) / len(nums)
                std_v = math.sqrt(var_v)
                q1 = _quantile(s_nums, 0.25)
                q3 = _quantile(s_nums, 0.75)
                iqr = q3 - q1
                low_fence = q1 - 1.5 * iqr
                high_fence = q3 + 1.5 * iqr
                iqr_outliers = sum(1 for x in nums if iqr > 0 and (x < low_fence or x > high_fence))
                if iqr_outliers > 0:
                    findings.append(
                        IntelligenceFinding(
                            finding_id=f"tabular_iqr_outliers_{col}",
                            category="anomalies",
                            severity="info",
                            title=f"IQR outliers detected in numeric column {col!r}",
                            description=(
                                f"{iqr_outliers} values fall outside [Q1-1.5*IQR, Q3+1.5*IQR]. "
                                "Rows are preserved (non-destructive)."
                            ),
                            evidence={
                                "column": col,
                                "iqr_outliers": iqr_outliers,
                                "q1": q1,
                                "q3": q3,
                            },
                            affected_count=iqr_outliers,
                            recommended_action=(
                                f"Review numeric outliers in {col!r} before transformation."
                            ),
                            measurement_type="heuristic",
                        )
                    )
                numeric_stats.append(
                    NumericColumnStats(
                        column=col,
                        count=len(nums),
                        null_count=null_counts[col],
                        min_value=min(nums),
                        max_value=max(nums),
                        mean_value=round(mean_v, 4),
                        std_value=round(std_v, 4),
                        q1=round(q1, 4),
                        q3=round(q3, 4),
                        iqr_outlier_count=iqr_outliers,
                        range_violation_count=range_violations.get(col, 0),
                    )
                )
                if len(set(nums)) <= 1:
                    constant_columns.append(col)
            else:
                freq = Counter(str(v) for v in vals)
                if len(freq) <= 25:
                    categorical_distributions[col] = dict(freq.most_common(25))
                if len(freq) <= 1:
                    constant_columns.append(col)
                elif vals:
                    top_count = freq.most_common(1)[0][1]
                    if top_count / len(vals) >= 0.95 and len(vals) >= 10:
                        low_info_columns.append(col)

        if constant_columns:
            findings.append(
                IntelligenceFinding(
                    finding_id="tabular_constant_columns",
                    category="diversity",
                    severity="warning",
                    title="Constant columns detected",
                    description=(
                        f"Columns with only 1 unique value: {', '.join(constant_columns)}."
                    ),
                    evidence={"constant_columns": constant_columns},
                    affected_count=len(constant_columns),
                    recommended_action=(
                        "Verify whether constant columns should vary across records."
                    ),
                    measurement_type="measured",
                )
            )

        # High numeric correlation pairs
        high_corr_pairs: list[dict[str, Any]] = []
        num_cols = sorted(numeric_col_series.keys())
        for i in range(len(num_cols)):
            for j in range(i + 1, len(num_cols)):
                c1, c2 = num_cols[i], num_cols[j]
                if len(numeric_col_series[c1]) == len(numeric_col_series[c2]):
                    corr = _pearson(numeric_col_series[c1], numeric_col_series[c2])
                    if corr is not None and abs(corr) >= 0.90:
                        high_corr_pairs.append(
                            {"col_a": c1, "col_b": c2, "pearson_r": round(corr, 4)}
                        )

        if high_corr_pairs:
            findings.append(
                IntelligenceFinding(
                    finding_id="tabular_high_correlation",
                    category="distribution",
                    severity="info",
                    title="Highly correlated numeric columns detected",
                    description=f"Found {len(high_corr_pairs)} column pairs with |r| >= 0.90.",
                    evidence={"pairs": high_corr_pairs},
                    affected_count=len(high_corr_pairs),
                    recommended_action=(
                        "Inspect collinear columns for redundant synthetic generation."
                    ),
                    measurement_type="measured",
                )
            )

        # Cross-column consistency (e.g. min_* <= max_*, start_* <= end_*)
        cross_col_violations = 0
        for r in records:
            for k in list(r.keys()):
                if k.startswith("min_") and f"max_{k[4:]}" in r:
                    v_min, v_max = r.get(k), r.get(f"max_{k[4:]}")
                    if (
                        isinstance(v_min, (int, float))
                        and isinstance(v_max, (int, float))
                        and v_min > v_max
                    ):
                        cross_col_violations += 1
        if cross_col_violations > 0:
            findings.append(
                IntelligenceFinding(
                    finding_id="tabular_cross_column_violation",
                    category="validation",
                    severity="error",
                    title="Cross-column consistency violations",
                    description=f"{cross_col_violations} rows violate min_X <= max_X consistency.",
                    evidence={"cross_column_violation_count": cross_col_violations},
                    affected_count=cross_col_violations,
                    recommended_action="Fix or regenerate rows violating cross-column invariants.",
                    measurement_type="measured",
                )
            )

        # Train/test leakage indicators if 'split' column exists
        leakage_count = 0
        split_buckets: dict[str, list[dict[str, Any]]] = {}
        for r in records:
            sp = r.get("split")
            if isinstance(sp, str) and sp.strip():
                row_without_split = {k: v for k, v in r.items() if k != "split"}
                split_buckets.setdefault(sp.strip(), []).append(row_without_split)
        if len(split_buckets) >= 2:
            leak_findings = LeakageDetector().detect(split_buckets)
            leakage_count = sum(lf.count for lf in leak_findings)
            if leakage_count > 0:
                findings.append(
                    IntelligenceFinding(
                        finding_id="tabular_split_leakage",
                        category="leakage",
                        severity="error",
                        title="Cross-split data leakage detected",
                        description=(
                            f"{leakage_count} duplicate/overlapping records detected across splits."
                        ),
                        evidence={"leakage_indicator_count": leakage_count},
                        affected_count=leakage_count,
                        recommended_action=(
                            "Deduplicate before splitting or regenerate overlapping records."
                        ),
                        measurement_type="measured",
                    )
                )

        duplicate_summary = {
            "input_record_count": row_count,
            "unique_record_count": max(0, row_count - duplicate_row_count),
            "exact_duplicate_count": duplicate_row_count,
            "duplicate_key_count": duplicate_key_count,
            "duplicate_percentage": round((duplicate_row_count / row_count) * 100.0, 2)
            if row_count > 0
            else 0.0,
        }

        summary = TabularIntelligenceSummary(
            row_count=row_count,
            column_count=len(observed_cols),
            columns=observed_cols,
            schema_mismatch_count=schema_mismatch_count,
            null_counts_by_column=null_counts,
            null_rates_by_column=null_rates,
            type_violation_counts=type_violations,
            duplicate_row_count=duplicate_row_count,
            duplicate_key_count=duplicate_key_count,
            key_column=key_column,
            categorical_distributions=categorical_distributions,
            numeric_stats=numeric_stats,
            constant_columns=constant_columns,
            low_information_columns=low_info_columns,
            high_correlation_pairs=high_corr_pairs,
            cross_column_violation_count=cross_col_violations,
            leakage_indicator_count=leakage_count,
        )
        return summary, findings, duplicate_summary
