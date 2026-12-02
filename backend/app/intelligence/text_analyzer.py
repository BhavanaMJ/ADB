"""Deterministic text dataset intelligence analyzer (reuses DuplicateDetector)."""

import re
from collections import Counter
from typing import Any

from app.database.models.dataset_spec import DatasetSpecification
from app.intelligence.models import IntelligenceFinding, TextIntelligenceSummary
from app.validators.duplicate_detector import DuplicateDetector
from app.validators.models import DeduplicationConfig

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)
_PLACEHOLDER_RE = re.compile(r"(\{\{[^}]+\}\}|\[TODO\]|\[PLACEHOLDER\]|<mask>)", re.IGNORECASE)
_TEXT_CANDIDATE_KEYS = (
    "text",
    "prompt",
    "instruction",
    "question",
    "input",
    "query",
    "utterance",
    "content",
    "response",
    "output",
    "answer",
)
_LABEL_CANDIDATE_KEYS = ("label", "intent", "category", "class", "topic")


def detect_text_and_label_fields(
    records: list[dict[str, Any]],
    spec: DatasetSpecification | None = None,
) -> tuple[list[str], str | None]:
    """Identify primary text fields and label/intent field from schema or records."""
    text_fields: list[str] = []
    label_field: str | None = None

    if spec is not None and isinstance(spec.schema_definition, dict):
        fields = spec.schema_definition.get("fields") or spec.schema_definition.get("columns") or []
        if isinstance(fields, list):
            for f in fields:
                if not isinstance(f, dict):
                    continue
                name = str(f.get("name") or "").strip()
                ftype = str(f.get("field_type") or f.get("type") or "").lower()
                if not name:
                    continue
                if name in _LABEL_CANDIDATE_KEYS and label_field is None:
                    label_field = name
                elif (
                    ftype in ("string", "text", "")
                    and name not in ("record_id", "id", "split", "origin")
                    and (name in _TEXT_CANDIDATE_KEYS or not f.get("allowed_values"))
                ):
                    text_fields.append(name)

    sample_keys: list[str] = []
    for r in records[:20]:
        for k in r:
            if k not in sample_keys:
                sample_keys.append(k)

    if label_field is None:
        for k in _LABEL_CANDIDATE_KEYS:
            if k in sample_keys:
                label_field = k
                break

    if not text_fields:
        for k in _TEXT_CANDIDATE_KEYS:
            if k in sample_keys and k != label_field:
                text_fields.append(k)
        if not text_fields:
            for k in sample_keys:
                if k in ("record_id", "id", "split", "origin", label_field):
                    continue
                if any(isinstance(r.get(k), str) for r in records[:10]):
                    text_fields.append(k)

    return text_fields, label_field


class TextIntelligenceAnalyzer:
    """Analyzes text datasets for duplicates, balance, diversity, boilerplate, and anomalies."""

    def __init__(self, duplicate_detector: DuplicateDetector | None = None) -> None:
        self._dedup = duplicate_detector or DuplicateDetector()

    def analyze(
        self,
        records: list[dict[str, Any]],
        *,
        spec: DatasetSpecification | None = None,
        near_duplicate_enabled: bool = True,
        near_duplicate_threshold: float = 0.80,
    ) -> tuple[TextIntelligenceSummary, list[IntelligenceFinding], dict[str, Any]]:
        findings: list[IntelligenceFinding] = []
        text_fields, label_field = detect_text_and_label_fields(records, spec)

        dedup_report = self._dedup.run(
            records,
            config=DeduplicationConfig(
                enabled=True,
                normalize_text=True,
                case_sensitive=False,
                near_duplicate_enabled=near_duplicate_enabled,
                near_duplicate_threshold=near_duplicate_threshold,
                comparison_fields=text_fields,
            ),
        )
        m = dedup_report.metrics
        duplicate_summary = {
            "input_record_count": m.input_record_count,
            "unique_record_count": m.unique_record_count,
            "exact_duplicate_count": m.exact_duplicate_count,
            "normalized_duplicate_count": m.normalized_duplicate_count,
            "near_duplicate_candidate_count": m.near_duplicate_candidate_count,
            "duplicate_percentage": m.duplicate_percentage,
        }

        if m.exact_duplicate_count > 0 or m.normalized_duplicate_count > 0:
            findings.append(
                IntelligenceFinding(
                    finding_id="text_duplicates_detected",
                    category="duplicates",
                    severity="warning",
                    title="Exact or normalized duplicate text records detected",
                    description=(
                        f"Found {m.exact_duplicate_count} exact and "
                        f"{m.normalized_duplicate_count} normalized duplicate records."
                    ),
                    evidence=duplicate_summary,
                    affected_count=m.exact_duplicate_count + m.normalized_duplicate_count,
                    recommended_action="Deduplicate or regenerate varied phrasing for duplicates.",
                    measurement_type="measured",
                )
            )

        if m.near_duplicate_candidate_count > 0:
            findings.append(
                IntelligenceFinding(
                    finding_id="text_near_duplicates_detected",
                    category="duplicates",
                    severity="warning",
                    title="Near-duplicate text records detected (token Jaccard)",
                    description=(
                        f"Found {m.near_duplicate_candidate_count} near-duplicate candidates "
                        f"at threshold {near_duplicate_threshold:.2f}."
                    ),
                    evidence={
                        "threshold": near_duplicate_threshold,
                        "count": m.near_duplicate_candidate_count,
                    },
                    affected_count=m.near_duplicate_candidate_count,
                    recommended_action=(
                        "Increase lexical diversity or regenerate near-duplicate items."
                    ),
                    measurement_type="heuristic",
                )
            )

        # Class / intent distribution
        class_counts: Counter[str] = Counter()
        if label_field is not None:
            for r in records:
                val = r.get(label_field)
                if val is not None and str(val).strip():
                    class_counts[str(val).strip()] += 1
        imbalance_ratio: float | None = None
        if len(class_counts) >= 2:
            counts = list(class_counts.values())
            min_c = min(counts)
            max_c = max(counts)
            imbalance_ratio = round(max_c / min_c, 3) if min_c > 0 else float(max_c)
            if imbalance_ratio >= 3.0:
                findings.append(
                    IntelligenceFinding(
                        finding_id="text_class_imbalance",
                        category="distribution",
                        severity="warning",
                        title="Class/intent imbalance detected",
                        description=(
                            f"Max-to-min class ratio is {imbalance_ratio:.2f} across "
                            f"{len(class_counts)} classes."
                        ),
                        evidence={
                            "class_distribution": dict(class_counts),
                            "imbalance_ratio": imbalance_ratio,
                        },
                        affected_count=sum(counts),
                        recommended_action=(
                            "Run targeted regeneration for underrepresented classes."
                        ),
                        measurement_type="measured",
                    )
                )

        # Linguistic diversity, boilerplate templates, malformed/contradictory, length, edge cases
        all_tokens: list[str] = []
        prefix_counts: Counter[str] = Counter()
        char_lengths: list[int] = []
        malformed_count = 0
        length_anomaly_count = 0
        edge_cases: Counter[str] = Counter(
            {"negation": 0, "numeric_or_code": 0, "question_or_punctuation": 0, "short_boundary": 0}
        )

        for r in records:
            combined_parts: list[str] = []
            missing_primary = False
            for tf in text_fields:
                raw = r.get(tf)
                if raw is None or not isinstance(raw, str) or not raw.strip():
                    missing_primary = True
                    continue
                combined_parts.append(raw)
                if _PLACEHOLDER_RE.search(raw):
                    malformed_count += 1
            if missing_primary or (not text_fields and not combined_parts):
                malformed_count += 1
                continue

            combined = " ".join(combined_parts).strip()
            char_lengths.append(len(combined))
            if len(combined) < 5 or "\x00" in combined or "   " in combined:
                length_anomaly_count += 1
            if len(combined) <= 15:
                edge_cases["short_boundary"] += 1
            if any(
                neg in combined.casefold().split()
                for neg in ("not", "never", "no", "cannot", "without")
            ):
                edge_cases["negation"] += 1
            if any(ch.isdigit() for ch in combined) or "`" in combined:
                edge_cases["numeric_or_code"] += 1
            if any(ch in combined for ch in ("?", "!", ";", ":")):
                edge_cases["question_or_punctuation"] += 1

            tokens = _TOKEN_RE.findall(combined.casefold())
            all_tokens.extend(tokens)
            if len(tokens) >= 4:
                prefix_counts[" ".join(tokens[:4])] += 1

        vocab_size = len(set(all_tokens))
        ttr = round(vocab_size / len(all_tokens), 4) if all_tokens else 0.0
        repeated_template_count = sum(c for c in prefix_counts.values() if c >= 3)

        if repeated_template_count > 0:
            top_templates = {k: v for k, v in prefix_counts.items() if v >= 3}
            findings.append(
                IntelligenceFinding(
                    finding_id="text_repeated_templates",
                    category="diversity",
                    severity="warning",
                    title="Repeated opening templates / boilerplate detected",
                    description=(
                        f"{repeated_template_count} records share repeated "
                        "4-token opening templates."
                    ),
                    evidence={"templates": top_templates},
                    affected_count=repeated_template_count,
                    recommended_action="Diversify phrasing and prompt templates.",
                    measurement_type="heuristic",
                )
            )

        if records and ttr < 0.25 and len(all_tokens) >= 30:
            findings.append(
                IntelligenceFinding(
                    finding_id="text_low_lexical_diversity",
                    category="diversity",
                    severity="warning",
                    title="Low lexical diversity (type-token ratio)",
                    description=f"Type-token ratio is {ttr:.3f} across {len(all_tokens)} tokens.",
                    evidence={"type_token_ratio": ttr, "vocabulary_size": vocab_size},
                    affected_count=len(records),
                    recommended_action="Regenerate repetitive samples with varied vocabulary.",
                    measurement_type="measured",
                )
            )

        if malformed_count > 0:
            findings.append(
                IntelligenceFinding(
                    finding_id="text_malformed_or_missing_fields",
                    category="integrity",
                    severity="error",
                    title="Missing, empty, or placeholder text fields detected",
                    description=(
                        f"{malformed_count} records have empty text fields "
                        "or unresolved placeholders."
                    ),
                    evidence={"malformed_count": malformed_count},
                    affected_count=malformed_count,
                    recommended_action="Fix or regenerate malformed records before export.",
                    measurement_type="measured",
                )
            )

        if length_anomaly_count > 0:
            findings.append(
                IntelligenceFinding(
                    finding_id="text_length_formatting_anomalies",
                    category="anomalies",
                    severity="warning",
                    title="Text length or whitespace formatting anomalies",
                    description=(
                        f"{length_anomaly_count} records have ultra-short text "
                        "or formatting anomalies."
                    ),
                    evidence={"length_anomalies_count": length_anomaly_count},
                    affected_count=length_anomaly_count,
                    recommended_action="Normalize whitespace and regenerate ultra-short records.",
                    measurement_type="measured",
                )
            )

        if records and sum(edge_cases.values()) == 0:
            findings.append(
                IntelligenceFinding(
                    finding_id="text_missing_edge_cases",
                    category="coverage",
                    severity="info",
                    title="Limited boundary and edge-case coverage",
                    description=(
                        "No negation, numeric/code, short-boundary, "
                        "or punctuation edge cases detected."
                    ),
                    evidence={"edge_case_counts": dict(edge_cases)},
                    affected_count=0,
                    recommended_action=(
                        "Include boundary, negation, and formatting edge cases in generation."
                    ),
                    measurement_type="heuristic",
                )
            )

        summary = TextIntelligenceSummary(
            record_count=len(records),
            text_fields=text_fields,
            label_field=label_field,
            exact_duplicate_count=m.exact_duplicate_count,
            normalized_duplicate_count=m.normalized_duplicate_count,
            near_duplicate_count=m.near_duplicate_candidate_count,
            semantic_similarity_checked=False,
            semantic_near_duplicate_count=None,
            class_distribution=dict(sorted(class_counts.items())),
            imbalance_ratio=imbalance_ratio,
            vocabulary_size=vocab_size,
            type_token_ratio=ttr,
            repeated_template_count=repeated_template_count,
            length_anomalies_count=length_anomaly_count,
            malformed_or_contradictory_count=malformed_count,
            edge_case_counts=dict(edge_cases),
            min_char_length=min(char_lengths) if char_lengths else None,
            max_char_length=max(char_lengths) if char_lengths else None,
            avg_char_length=round(sum(char_lengths) / len(char_lengths), 2)
            if char_lengths
            else None,
        )
        return summary, findings, duplicate_summary
