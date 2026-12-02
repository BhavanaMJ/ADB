"""Transparent deterministic quality and dataset-type-specific metrics."""

from collections import Counter
from typing import Any

from app.benchmarking.models import DatasetProfile, QualityMetric
from app.registries import DatasetSchemaDefinition


def _length_stats(values: list[str]) -> dict[str, Any]:
    if not values:
        return {"count": 0, "min": 0, "max": 0, "avg": 0.0}
    lengths = [len(v.strip()) for v in values]
    return {
        "count": len(lengths),
        "min": min(lengths),
        "max": max(lengths),
        "avg": round(sum(lengths) / len(lengths), 2),
    }


class QualityMetricsCalculator:
    """Computes transparent quality metrics without opaque or fabricated scores."""

    def compute_quality_metrics(
        self,
        records: list[dict[str, Any]],
        profile: DatasetProfile,
        *,
        schema: DatasetSchemaDefinition | None = None,
    ) -> tuple[list[QualityMetric], list[QualityMetric]]:
        """Compute core quality metrics and explicitly mark unsupported metrics."""
        total = profile.total_records
        unsupported: list[QualityMetric] = []

        if total == 0:
            empty_metrics = [
                QualityMetric(
                    name="completeness",
                    value=0.0,
                    scale="0-100",
                    unit="percent",
                    formula="non_null_required_cells / total_required_cells * 100",
                    interpretation="Dataset is empty; completeness is 0%.",
                ),
                QualityMetric(
                    name="uniqueness",
                    value=0.0,
                    scale="0-100",
                    unit="percent",
                    formula="unique_records / total_records * 100",
                    interpretation="Dataset is empty; uniqueness is 0%.",
                ),
                QualityMetric(
                    name="schema_compliance",
                    value=0.0,
                    scale="0-100",
                    unit="percent",
                    formula="valid_records / total_records * 100",
                    interpretation="Dataset is empty; schema compliance is 0%.",
                ),
            ]
            unsupported.extend(self._unsupported_model_metrics())
            return empty_metrics, unsupported

        # Completeness across declared (or observed) fields
        field_names = (
            [spec.name for spec in schema.fields if spec.required]
            if schema is not None
            else [fp.field_name for fp in profile.field_profiles]
        )
        if not field_names:
            completeness_pct = 100.0
        else:
            total_cells = total * len(field_names)
            populated = 0
            for r in records:
                for fname in field_names:
                    val = r.get(fname)
                    if val is not None and (not isinstance(val, str) or val.strip() != ""):
                        populated += 1
            completeness_pct = round((populated / total_cells) * 100.0, 2)

        uniqueness_pct = round((profile.unique_records / total) * 100.0, 2)
        duplicate_rate_pct = round((profile.duplicate_records / total) * 100.0, 2)

        # Structural consistency: fraction of records having all declared required keys
        declared = [spec.name for spec in schema.fields] if schema is not None else field_names
        consistent_records = sum(
            1 for r in records if all(k in r and r[k] is not None for k in declared)
        )
        structural_consistency_pct = round((consistent_records / total) * 100.0, 2)

        # Data coverage: fraction of records with non-empty primary text content
        covered = sum(
            1
            for r in records
            if any(
                isinstance(v, str) and v.strip() != ""
                for k, v in r.items()
                if k not in ("record_id", "origin")
            )
        )
        data_coverage_pct = round((covered / total) * 100.0, 2)

        metrics: list[QualityMetric] = [
            QualityMetric(
                name="completeness",
                value=completeness_pct,
                scale="0-100",
                unit="percent",
                formula="populated_required_cells / total_required_cells * 100",
                interpretation=(
                    "Percentage of required fields with non-null, non-empty values. "
                    "Does not measure factual accuracy."
                ),
            ),
            QualityMetric(
                name="uniqueness",
                value=uniqueness_pct,
                scale="0-100",
                unit="percent",
                formula="unique_canonical_records / total_records * 100",
                interpretation="Percentage of records with distinct canonical content.",
            ),
            QualityMetric(
                name="schema_compliance",
                value=profile.schema_validity_percentage,
                scale="0-100",
                unit="percent",
                formula="schema_valid_records / total_records * 100",
                interpretation="Percentage of records passing deterministic schema validation.",
            ),
            QualityMetric(
                name="structural_consistency",
                value=structural_consistency_pct,
                scale="0-100",
                unit="percent",
                formula="records_with_all_declared_fields / total_records * 100",
                interpretation="Consistency of field presence across all records.",
            ),
            QualityMetric(
                name="duplicate_rate",
                value=duplicate_rate_pct,
                scale="0-100",
                unit="percent",
                formula="duplicate_records / total_records * 100",
                interpretation="Percentage of duplicate records present in the input.",
            ),
            QualityMetric(
                name="data_coverage",
                value=data_coverage_pct,
                scale="0-100",
                unit="percent",
                formula="records_with_non_empty_content / total_records * 100",
                interpretation="Percentage of records containing non-empty payload text.",
            ),
        ]

        # Class/category balance
        balance_dist = profile.label_distribution or profile.category_distribution
        if balance_dist:
            counts = list(balance_dist.values())
            min_c = min(counts)
            max_c = max(counts)
            balance_ratio = round(min_c / max_c, 4) if max_c > 0 else 0.0
            metrics.append(
                QualityMetric(
                    name="class_category_balance",
                    value=balance_ratio,
                    scale="0.0-1.0",
                    unit="ratio",
                    formula="min_class_count / max_class_count",
                    interpretation=(
                        "1.0 indicates perfectly balanced classes/categories; lower values "
                        "indicate skew."
                    ),
                )
            )
        else:
            unsupported.append(
                QualityMetric(
                    name="class_category_balance",
                    value=None,
                    scale="0.0-1.0",
                    unit="ratio",
                    formula="min_class_count / max_class_count",
                    interpretation="Not applicable when no category or label values exist.",
                    supported=False,
                    status="unsupported",
                    missing_prerequisites=["category or label field values"],
                )
            )

        unsupported.extend(self._unsupported_model_metrics())
        return metrics, unsupported

    @staticmethod
    def _unsupported_model_metrics() -> list[QualityMetric]:
        return [
            QualityMetric(
                name="model_accuracy",
                value=None,
                scale="0.0-1.0",
                unit="ratio",
                formula="correct_predictions / total_evaluated_records",
                interpretation=(
                    "Model performance metrics are unsupported without explicit prediction "
                    "and ground-truth reference fields."
                ),
                supported=False,
                status="unsupported",
                missing_prerequisites=["prediction_field", "ground_truth_field"],
            ),
            QualityMetric(
                name="macro_f1",
                value=None,
                scale="0.0-1.0",
                unit="ratio",
                formula="mean(2 * precision_c * recall_c / (precision_c + recall_c))",
                interpretation=(
                    "Macro F1 is unsupported without explicit prediction and reference labels."
                ),
                supported=False,
                status="unsupported",
                missing_prerequisites=["prediction_field", "ground_truth_field"],
            ),
        ]

    @staticmethod
    def compute_dataset_type_metrics(
        dataset_type: str,
        records: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Compute dataset-type-specific deterministic statistics."""
        total = len(records)
        if dataset_type == "qa-pairs":
            questions = [str(r.get("question") or "") for r in records]
            answers = [str(r.get("answer") or "") for r in records]
            empty_q = sum(1 for q in questions if not q.strip())
            empty_a = sum(1 for a in answers if not a.strip())
            unique_q = len({q.strip() for q in questions if q.strip()})
            ans_counts = Counter(a.strip() for a in answers if a.strip())
            dup_answers = sum(c - 1 for c in ans_counts.values() if c > 1)
            complete_qa = sum(
                1 for q, a in zip(questions, answers, strict=True) if q.strip() and a.strip()
            )
            cats = dict(
                Counter(str(r["category"]) for r in records if r.get("category") not in (None, ""))
            )
            return {
                "dataset_type": "qa-pairs",
                "question_length_distribution": _length_stats(questions),
                "answer_length_distribution": _length_stats(answers),
                "empty_question_count": empty_q,
                "empty_answer_count": empty_a,
                "unique_question_count": unique_q,
                "question_uniqueness_ratio": round(unique_q / total, 4) if total else 0.0,
                "duplicate_answer_count": dup_answers,
                "category_distribution": cats,
                "qa_completeness_ratio": round(complete_qa / total, 4) if total else 0.0,
            }

        if dataset_type == "instruction-tuning":
            instructions = [str(r.get("instruction") or "") for r in records]
            responses = [str(r.get("response") or "") for r in records]
            inputs_present = sum(
                1 for r in records if isinstance(r.get("input"), str) and r["input"].strip()
            )
            empty_inst = sum(1 for i in instructions if not i.strip())
            empty_resp = sum(1 for r in responses if not r.strip())
            unique_inst = len({i.strip() for i in instructions if i.strip()})
            cats = dict(
                Counter(str(r["category"]) for r in records if r.get("category") not in (None, ""))
            )
            return {
                "dataset_type": "instruction-tuning",
                "instruction_length_distribution": _length_stats(instructions),
                "response_length_distribution": _length_stats(responses),
                "input_context_available_count": inputs_present,
                "input_context_availability_ratio": (
                    round(inputs_present / total, 4) if total else 0.0
                ),
                "empty_instruction_count": empty_inst,
                "empty_response_count": empty_resp,
                "unique_instruction_count": unique_inst,
                "instruction_uniqueness_ratio": round(unique_inst / total, 4) if total else 0.0,
                "category_distribution": cats,
            }

        if dataset_type == "classification":
            texts = [str(r.get("text") or "") for r in records]
            labels = [str(r.get("label") or "").strip() for r in records]
            missing_labels = sum(1 for lbl in labels if not lbl)
            label_dist = dict(Counter(lbl for lbl in labels if lbl))
            counts = list(label_dist.values())
            imbalance = (
                round(max(counts) / min(counts), 2)
                if len(counts) >= 2 and min(counts) > 0
                else (1.0 if len(counts) == 1 else None)
            )
            # Detect duplicate text assigned to multiple distinct labels
            text_to_labels: dict[str, set[str]] = {}
            for txt, lbl in zip(texts, labels, strict=True):
                norm = " ".join(txt.split()).casefold()
                if norm and lbl:
                    text_to_labels.setdefault(norm, set()).add(lbl)
            dup_across_labels = sum(1 for lbls in text_to_labels.values() if len(lbls) > 1)
            return {
                "dataset_type": "classification",
                "num_classes": len(label_dist),
                "label_distribution": label_dist,
                "records_per_class": label_dist,
                "class_imbalance_ratio": imbalance,
                "missing_label_count": missing_labels,
                "duplicate_text_across_labels_count": dup_across_labels,
                "text_length_distribution": _length_stats(texts),
            }

        return {"dataset_type": dataset_type, "record_count": total}

