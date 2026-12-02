"""Optional deterministic dataset splitting and cross-split leakage detection."""

import hashlib
import json
import random
from collections import defaultdict
from typing import Any

from app.benchmarking.exceptions import SplitGenerationError
from app.benchmarking.models import LeakageFinding, SplitConfig, SplitResult


def _canonical_content_hash(record: dict[str, Any]) -> str:
    content = {k: v for k, v in record.items() if k != "record_id"} or record
    raw = json.dumps(content, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _normalized_text_signature(record: dict[str, Any]) -> str:
    parts = [
        " ".join(str(v).split()).casefold()
        for k, v in sorted(record.items())
        if isinstance(v, str) and k not in ("record_id", "origin", "label", "category")
    ]
    return " | ".join(p for p in parts if p)


class SplitGenerator:
    """Generates reproducible train/validation/test splits without record overlap."""

    def generate(
        self,
        records: list[dict[str, Any]],
        config: SplitConfig,
    ) -> SplitResult:
        """Split records deterministically according to SplitConfig."""
        if not config.enabled:
            return SplitResult(
                enabled=False,
                random_seed=config.random_seed,
                stratification_requested=bool(config.stratify_by),
                stratified_applied=False,
                split_counts={"full": len(records)},
                splits={"full": [dict(r) for r in records]},
            )

        ratio_sum = config.train_ratio + config.validation_ratio + config.test_ratio
        if abs(ratio_sum - 1.0) > 1e-6:
            raise SplitGenerationError(
                f"Split ratios must sum to 1.0 (got {ratio_sum:.6f})"
            )

        total = len(records)
        if total == 0:
            return SplitResult(
                enabled=True,
                random_seed=config.random_seed,
                stratification_requested=bool(config.stratify_by),
                stratified_applied=False,
                split_counts={"train": 0, "validation": 0, "test": 0},
                limitations=["Dataset is empty; all splits contain zero records."],
                splits={"train": [], "validation": [], "test": []},
            )

        rng = random.Random(config.random_seed)
        limitations: list[str] = []
        stratified_applied = False
        stratification_requested = bool(config.stratify_by)

        active_splits = [
            name
            for name, ratio in (
                ("train", config.train_ratio),
                ("validation", config.validation_ratio),
                ("test", config.test_ratio),
            )
            if ratio > 0
        ]

        if config.stratify_by:
            by_stratum: dict[str, list[dict[str, Any]]] = defaultdict(list)
            missing_stratum = False
            for r in records:
                val = r.get(config.stratify_by)
                if val is None or (isinstance(val, str) and not val.strip()):
                    missing_stratum = True
                    break
                by_stratum[str(val)].append(dict(r))

            min_group_size = min((len(g) for g in by_stratum.values()), default=0)
            if missing_stratum:
                limitations.append(
                    f"Stratification on {config.stratify_by!r} disabled: "
                    "one or more records are missing the stratification field."
                )
            elif min_group_size < len(active_splits):
                limitations.append(
                    f"Stratification on {config.stratify_by!r} not possible: "
                    f"smallest class has {min_group_size} record(s), fewer than "
                    f"{len(active_splits)} active splits."
                )
            else:
                train_split: list[dict[str, Any]] = []
                val_split: list[dict[str, Any]] = []
                test_split: list[dict[str, Any]] = []
                for stratum_key in sorted(by_stratum.keys()):
                    group = list(by_stratum[stratum_key])
                    rng.shuffle(group)
                    n_group = len(group)
                    n_val = (
                        max(1, round(n_group * config.validation_ratio))
                        if config.validation_ratio > 0
                        else 0
                    )
                    n_test = (
                        max(1, round(n_group * config.test_ratio))
                        if config.test_ratio > 0
                        else 0
                    )
                    while n_val + n_test >= n_group and (n_val > 0 or n_test > 0):
                        if n_test >= n_val and n_test > 0:
                            n_test -= 1
                        elif n_val > 0:
                            n_val -= 1
                    n_train = n_group - n_val - n_test
                    train_split.extend(group[:n_train])
                    val_split.extend(group[n_train : n_train + n_val])
                    test_split.extend(group[n_train + n_val :])
                rng.shuffle(train_split)
                rng.shuffle(val_split)
                rng.shuffle(test_split)
                stratified_applied = True
                return SplitResult(
                    enabled=True,
                    random_seed=config.random_seed,
                    stratification_requested=True,
                    stratified_applied=True,
                    split_counts={
                        "train": len(train_split),
                        "validation": len(val_split),
                        "test": len(test_split),
                    },
                    limitations=limitations,
                    splits={
                        "train": train_split,
                        "validation": val_split,
                        "test": test_split,
                    },
                )

        shuffled = [dict(r) for r in records]
        rng.shuffle(shuffled)
        n_val = round(total * config.validation_ratio) if config.validation_ratio > 0 else 0
        n_test = round(total * config.test_ratio) if config.test_ratio > 0 else 0
        if n_val + n_test > total:
            overflow = (n_val + n_test) - total
            reduce_test = min(n_test, overflow)
            n_test -= reduce_test
            overflow -= reduce_test
            n_val = max(0, n_val - overflow)
        n_train = total - n_val - n_test

        train_rows = shuffled[:n_train]
        val_rows = shuffled[n_train : n_train + n_val]
        test_rows = shuffled[n_train + n_val :]

        return SplitResult(
            enabled=True,
            random_seed=config.random_seed,
            stratification_requested=stratification_requested,
            stratified_applied=stratified_applied,
            split_counts={
                "train": len(train_rows),
                "validation": len(val_rows),
                "test": len(test_rows),
            },
            limitations=limitations,
            splits={"train": train_rows, "validation": val_rows, "test": test_rows},
        )


class LeakageDetector:
    """Detects exact, normalized-text, record-ID, and label leakage across splits."""

    LIMITATIONS: tuple[str, ...] = (
        "Lexical and canonical-hash leakage checks do not detect semantic paraphrases.",
        "External pre-training corpus contamination cannot be detected locally.",
    )

    def detect(self, splits: dict[str, list[dict[str, Any]]]) -> list[LeakageFinding]:
        """Inspect splits for cross-split overlaps and potential label leakage."""
        split_names = [name for name, rows in splits.items() if rows and name != "full"]
        if len(split_names) < 2:
            return []

        findings: list[LeakageFinding] = []
        id_locations: dict[str, set[str]] = defaultdict(set)
        exact_locations: dict[str, list[tuple[str, str]]] = defaultdict(list)
        norm_locations: dict[str, list[tuple[str, str, str | None]]] = defaultdict(list)

        for sname in split_names:
            for idx, record in enumerate(splits[sname]):
                rec_id = str(record.get("record_id") or f"{sname}-{idx}")
                if record.get("record_id"):
                    id_locations[str(record["record_id"])].add(sname)

                exact_locations[_canonical_content_hash(record)].append((sname, rec_id))
                sig = _normalized_text_signature(record)
                if sig:
                    lbl = str(record["label"]) if record.get("label") is not None else None
                    norm_locations[sig].append((sname, rec_id, lbl))

        dup_ids = sorted(rid for rid, locs in id_locations.items() if len(locs) > 1)
        if dup_ids:
            involved = sorted({loc for rid in dup_ids for loc in id_locations[rid]})
            findings.append(
                LeakageFinding(
                    leakage_type="duplicate_record_id_across_splits",
                    severity="error",
                    splits_involved=involved,
                    affected_record_ids=dup_ids,
                    count=len(dup_ids),
                    description=f"{len(dup_ids)} record_id(s) appear in multiple splits.",
                )
            )

        exact_leaks = [
            entries
            for entries in exact_locations.values()
            if len({sname for sname, _ in entries}) > 1
        ]
        if exact_leaks:
            affected = sorted({rid for entries in exact_leaks for _, rid in entries})
            involved = sorted({sname for entries in exact_leaks for sname, _ in entries})
            findings.append(
                LeakageFinding(
                    leakage_type="exact_record_overlap",
                    severity="warning",
                    splits_involved=involved,
                    affected_record_ids=affected,
                    count=len(exact_leaks),
                    description=(
                        f"{len(exact_leaks)} exact canonical record group(s) appear across "
                        "multiple splits."
                    ),
                )
            )

        norm_leaks = [
            entries
            for entries in norm_locations.values()
            if len({sname for sname, _, _ in entries}) > 1
        ]
        if norm_leaks:
            affected = sorted({rid for entries in norm_leaks for _, rid, _ in entries})
            involved = sorted({sname for entries in norm_leaks for sname, _, _ in entries})
            findings.append(
                LeakageFinding(
                    leakage_type="normalized_text_overlap",
                    severity="warning",
                    splits_involved=involved,
                    affected_record_ids=affected,
                    count=len(norm_leaks),
                    description=(
                        f"{len(norm_leaks)} normalized text signature(s) appear across "
                        "multiple splits."
                    ),
                )
            )
            label_leaks = [
                entries
                for entries in norm_leaks
                if any(lbl is not None for _, _, lbl in entries)
            ]
            if label_leaks:
                findings.append(
                    LeakageFinding(
                        leakage_type="potential_label_leakage",
                        severity="warning",
                        splits_involved=involved,
                        affected_record_ids=sorted(
                            {rid for entries in label_leaks for _, rid, _ in entries}
                        ),
                        count=len(label_leaks),
                        description=(
                            f"{len(label_leaks)} labeled text(s) overlap across splits, "
                            "creating potential label leakage."
                        ),
                    )
                )

        return findings

