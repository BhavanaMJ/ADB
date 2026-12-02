"""Deterministic dataset profiler."""

import hashlib
import json
from collections import Counter
from typing import Any

from app.benchmarking.models import DatasetProfile, FieldProfile
from app.registries import DatasetSchemaDefinition


def _type_label(value: Any) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    return type(value).__name__


class DatasetProfiler:
    """Computes deterministic statistical and structural profiles of datasets."""

    def profile(
        self,
        records: list[dict[str, Any]],
        *,
        schema: DatasetSchemaDefinition | None = None,
        valid_record_count: int | None = None,
        split_counts: dict[str, int] | None = None,
    ) -> DatasetProfile:
        """Compute DatasetProfile safely even for empty datasets or missing fields."""
        total = len(records)
        if total == 0:
            return DatasetProfile(
                total_records=0,
                unique_records=0,
                duplicate_records=0,
                dataset_size_bytes=0,
                schema_validity_percentage=0.0,
                split_counts=dict(split_counts or {}),
            )

        serialized = "\n".join(json.dumps(r, ensure_ascii=False, sort_keys=True) for r in records)
        size_bytes = len(serialized.encode("utf-8"))

        seen_hashes: set[str] = set()
        for r in records:
            content = {k: v for k, v in r.items() if k != "record_id"} or r
            canonical = json.dumps(
                content, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            )
            digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
            seen_hashes.add(digest)
        unique_count = len(seen_hashes)
        duplicate_count = total - unique_count

        field_names: list[str] = []
        if schema is not None:
            field_names.extend(spec.name for spec in schema.fields)
        extra_names = sorted({k for r in records for k in r if k not in field_names})
        field_names.extend(extra_names)

        field_profiles: list[FieldProfile] = []
        for fname in field_names:
            missing = 0
            empty = 0
            types: Counter[str] = Counter()
            lengths: list[int] = []
            word_counts: list[int] = []

            for r in records:
                if fname not in r or r[fname] is None:
                    missing += 1
                    types["null"] += 1
                    continue
                val = r[fname]
                types[_type_label(val)] += 1
                if isinstance(val, str):
                    stripped = val.strip()
                    if not stripped:
                        empty += 1
                    lengths.append(len(val))
                    word_counts.append(len(stripped.split()) if stripped else 0)
                elif isinstance(val, (list, dict)) and len(val) == 0:
                    empty += 1

            field_profiles.append(
                FieldProfile(
                    field_name=fname,
                    missing_count=missing,
                    empty_count=empty,
                    type_distribution=dict(types),
                    min_string_length=min(lengths) if lengths else None,
                    max_string_length=max(lengths) if lengths else None,
                    avg_string_length=(
                        round(sum(lengths) / len(lengths), 2) if lengths else None
                    ),
                    avg_word_count=(
                        round(sum(word_counts) / len(word_counts), 2) if word_counts else None
                    ),
                )
            )

        origin_dist = dict(Counter(str(r.get("origin") or "unknown") for r in records))
        cat_dist = dict(
            Counter(str(r["category"]) for r in records if r.get("category") not in (None, ""))
        )
        label_dist = dict(
            Counter(str(r["label"]) for r in records if r.get("label") not in (None, ""))
        )

        imbalance_target = label_dist or cat_dist
        imbalance_ratio: float | None = None
        if len(imbalance_target) >= 2:
            counts = list(imbalance_target.values())
            min_c = min(counts)
            max_c = max(counts)
            imbalance_ratio = round(max_c / min_c, 2) if min_c > 0 else None
        elif len(imbalance_target) == 1:
            imbalance_ratio = 1.0

        validity_pct = (
            round((valid_record_count / total) * 100.0, 2)
            if valid_record_count is not None
            else 100.0
        )

        return DatasetProfile(
            total_records=total,
            unique_records=unique_count,
            duplicate_records=duplicate_count,
            dataset_size_bytes=size_bytes,
            schema_validity_percentage=validity_pct,
            origin_distribution=origin_dist,
            category_distribution=cat_dist,
            label_distribution=label_dist,
            class_imbalance_ratio=imbalance_ratio,
            field_profiles=field_profiles,
            split_counts=dict(split_counts or {}),
        )
