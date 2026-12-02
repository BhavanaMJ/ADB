"""Deterministic data quality and provenance completeness validation."""

from collections import Counter
from typing import Any

from app.registries import DatasetSchemaDefinition
from app.validators.models import FindingSeverity, ValidationFinding

VALID_ORIGINS = frozenset({"synthetic", "sourced", "transformed"})


class QualityValidator:
    """Executes deterministic data quality rules across dataset records."""

    RULES_EXECUTED: tuple[str, ...] = (
        "QUALITY_EMPTY_OR_WHITESPACE_TEXT",
        "QUALITY_ABNORMALLY_SHORT_TEXT",
        "QUALITY_ABNORMALLY_LONG_TEXT",
        "QUALITY_INCONSISTENT_WHITESPACE",
        "QUALITY_INCOMPLETE_CONTENT",
        "QUALITY_REPETITIVE_TEXT",
        "QUALITY_MISSING_VALUE_RATE",
        "QUALITY_PROVENANCE_COMPLETENESS",
    )

    def __init__(
        self,
        *,
        short_text_threshold: int = 3,
        long_text_threshold: int = 20000,
        high_missing_rate_threshold: float = 0.2,
    ) -> None:
        self._short_threshold = short_text_threshold
        self._long_threshold = long_text_threshold
        self._high_missing_rate = high_missing_rate_threshold

    def validate(
        self,
        schema: DatasetSchemaDefinition,
        records: list[dict[str, Any]],
    ) -> tuple[list[ValidationFinding], dict[str, Any]]:
        """Run deterministic quality and provenance checks on dictionary records."""
        findings: list[ValidationFinding] = []
        if not records:
            return findings, {
                "origin_counts": {},
                "records_with_license": 0,
                "records_missing_license": 0,
                "records_missing_source_for_sourced": 0,
            }

        string_fields = [
            spec.name
            for spec in schema.fields
            if spec.field_type == "string" and spec.name not in ("record_id", "origin")
        ]
        all_field_names = [spec.name for spec in schema.fields]
        missing_counts: dict[str, int] = dict.fromkeys(all_field_names, 0)

        origin_counts: Counter[str] = Counter()
        records_with_license = 0
        records_missing_license = 0
        records_missing_source_for_sourced = 0
        text_signatures: Counter[str] = Counter()

        for idx, record in enumerate(records):
            if not isinstance(record, dict):
                continue
            rec_id = str(record.get("record_id") or f"row-{idx + 1}")

            for fname in all_field_names:
                if fname not in record or record[fname] is None:
                    missing_counts[fname] += 1

            populated_text_parts: list[str] = []
            for fname in string_fields:
                val = record.get(fname)
                if not isinstance(val, str):
                    continue
                stripped = val.strip()
                if not stripped:
                    findings.append(
                        ValidationFinding(
                            rule_id="QUALITY_EMPTY_OR_WHITESPACE_TEXT",
                            severity=FindingSeverity.WARNING,
                            record_id=rec_id,
                            field=fname,
                            message=f"Field {fname!r} is empty or whitespace-only.",
                            recommended_correction=f"Provide meaningful text for {fname!r}.",
                            blocking=False,
                        )
                    )
                    continue

                populated_text_parts.append(stripped.lower())
                if len(stripped) < self._short_threshold:
                    findings.append(
                        ValidationFinding(
                            rule_id="QUALITY_ABNORMALLY_SHORT_TEXT",
                            severity=FindingSeverity.WARNING,
                            record_id=rec_id,
                            field=fname,
                            message=(
                                f"Field {fname!r} is abnormally short ({len(stripped)} chars)."
                            ),
                            recommended_correction=(
                                f"Review {fname!r} to ensure content is complete."
                            ),
                            blocking=False,
                        )
                    )
                if len(val) > self._long_threshold:
                    findings.append(
                        ValidationFinding(
                            rule_id="QUALITY_ABNORMALLY_LONG_TEXT",
                            severity=FindingSeverity.WARNING,
                            record_id=rec_id,
                            field=fname,
                            message=(
                                f"Field {fname!r} is abnormally long ({len(val)} chars)."
                            ),
                            recommended_correction=(
                                f"Verify {fname!r} does not contain concatenated artifacts."
                            ),
                            blocking=False,
                        )
                    )
                if val != val.strip() or "  " in val or "\r\n" in val:
                    findings.append(
                        ValidationFinding(
                            rule_id="QUALITY_INCONSISTENT_WHITESPACE",
                            severity=FindingSeverity.INFO,
                            record_id=rec_id,
                            field=fname,
                            message=(
                                f"Field {fname!r} has leading/trailing or repeated whitespace."
                            ),
                            recommended_correction=(
                                f"Normalize whitespace in {fname!r} during curation."
                            ),
                            blocking=False,
                        )
                    )

            if not populated_text_parts:
                findings.append(
                    ValidationFinding(
                        rule_id="QUALITY_INCOMPLETE_CONTENT",
                        severity=FindingSeverity.WARNING,
                        record_id=rec_id,
                        message="Record has no non-empty text content across text fields.",
                        recommended_correction="Populate or remove empty candidate record.",
                        blocking=False,
                    )
                )
            else:
                sig = " | ".join(populated_text_parts)
                text_signatures[sig] += 1

            # Provenance tracking (separate from schema validity)
            origin = str(record.get("origin") or "unknown")
            origin_counts[origin] += 1
            license_val = record.get("license") or record.get("license_name")
            if isinstance(license_val, str) and license_val.strip():
                records_with_license += 1
            else:
                records_missing_license += 1

            if origin == "sourced":
                has_source = any(
                    isinstance(record.get(k), str) and str(record.get(k)).strip()
                    for k in ("source_url", "source_id", "source", "attribution")
                )
                if not has_source:
                    records_missing_source_for_sourced += 1
                    findings.append(
                        ValidationFinding(
                            rule_id="QUALITY_PROVENANCE_COMPLETENESS",
                            severity=FindingSeverity.WARNING,
                            record_id=rec_id,
                            field="source",
                            message=(
                                "Sourced record is missing source identifier, URL, or attribution."
                            ),
                            recommended_correction=(
                                "Attach source_id, source_url, or attribution metadata."
                            ),
                            blocking=False,
                        )
                    )

        # Repetitive text summary
        repetitive_count = sum(c - 1 for c in text_signatures.values() if c > 1)
        if repetitive_count > 0:
            findings.append(
                ValidationFinding(
                    rule_id="QUALITY_REPETITIVE_TEXT",
                    severity=FindingSeverity.INFO,
                    message=(
                        f"Detected {repetitive_count} record(s) with repeated text content."
                    ),
                    recommended_correction="Run deduplication or inspect repeated records.",
                    blocking=False,
                )
            )

        # Dataset-level missing-value rate
        total = len(records)
        for fname, miss_count in missing_counts.items():
            rate = miss_count / total
            if rate > self._high_missing_rate:
                findings.append(
                    ValidationFinding(
                        rule_id="QUALITY_MISSING_VALUE_RATE",
                        severity=FindingSeverity.WARNING,
                        field=fname,
                        message=(
                            f"Field {fname!r} is missing in {miss_count}/{total} "
                            f"records ({rate * 100:.1f}%)."
                        ),
                        recommended_correction=f"Investigate missing values in {fname!r}.",
                        blocking=False,
                    )
                )

        if records_missing_license > 0:
            findings.append(
                ValidationFinding(
                    rule_id="QUALITY_PROVENANCE_COMPLETENESS",
                    severity=FindingSeverity.INFO,
                    field="license",
                    message=(
                        f"{records_missing_license}/{total} record(s) lack explicit license "
                        "evidence; commercial readiness remains false."
                    ),
                    recommended_correction=(
                        "Attach verified license evidence before any commercial release."
                    ),
                    blocking=False,
                )
            )

        provenance_summary = {
            "origin_counts": dict(origin_counts),
            "records_with_license": records_with_license,
            "records_missing_license": records_missing_license,
            "records_missing_source_for_sourced": records_missing_source_for_sourced,
        }
        return findings, provenance_summary
