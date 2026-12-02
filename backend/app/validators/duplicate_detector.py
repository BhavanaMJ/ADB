"""Deterministic exact, normalized-text, and optional near-duplicate detection."""

import hashlib
import json
import re
import unicodedata
from datetime import datetime, timezone
from typing import Any

from app.storage import StorageService, workflow_artifact_prefix
from app.validators.models import (
    DeduplicationAuditEntry,
    DeduplicationConfig,
    DeduplicationMetrics,
    DeduplicationReport,
    DuplicateGroup,
)

_TOKEN_RE = re.compile(r"\w+", re.UNICODE)


def _canonical_json(payload: Any) -> str:
    """Serialize payload deterministically with sorted keys for SHA-256 hashing."""
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _normalize_text(value: str, *, case_sensitive: bool) -> str:
    """Apply Unicode NFKC, newline normalization, and whitespace collapsing."""
    normalized = unicodedata.normalize("NFKC", value)
    normalized = normalized.replace("\r\n", "\n").replace("\r", "\n")
    normalized = " ".join(normalized.split()).strip()
    if not case_sensitive:
        normalized = normalized.casefold()
    return normalized


def _tokenize(text: str) -> set[str]:
    return set(_TOKEN_RE.findall(text.casefold()))


def _jaccard_similarity(left: set[str], right: set[str]) -> float:
    if not left and not right:
        return 1.0
    if not left or not right:
        return 0.0
    union = left | right
    return len(left & right) / len(union)


class DuplicateDetector:
    """Detects exact, normalized-text, and optional near-duplicate records."""

    ENGINE_VERSION = "3.0.0"

    def run(
        self,
        records: list[dict[str, Any]],
        *,
        workflow_id: str = "standalone",
        project_id: str = "standalone",
        dataset_name: str = "dataset",
        config: DeduplicationConfig | None = None,
    ) -> DeduplicationReport:
        """Execute deterministic deduplication while preserving all input records."""
        cfg = config or DeduplicationConfig()
        generated_at = datetime.now(timezone.utc).isoformat()
        input_count = len(records)

        if not cfg.enabled or input_count == 0:
            return DeduplicationReport(
                workflow_id=workflow_id,
                project_id=project_id,
                dataset_name=dataset_name,
                generated_at=generated_at,
                config=cfg,
                metrics=DeduplicationMetrics(
                    input_record_count=input_count,
                    unique_record_count=input_count,
                    exact_duplicate_count=0,
                    normalized_duplicate_count=0,
                    near_duplicate_candidate_count=0,
                    rejected_duplicate_count=0,
                    accepted_record_count=input_count,
                    duplicate_percentage=0.0,
                    detection_method_counts={},
                ),
                accepted_records=[dict(r) for r in records],
                engine_version=self.ENGINE_VERSION,
            )

        exact_seen: dict[str, tuple[str, list[str]]] = {}
        norm_seen: dict[str, tuple[str, list[str]]] = {}
        accepted: list[dict[str, Any]] = []
        accepted_tokens: list[tuple[str, set[str], list[str]]] = []
        rejected: list[dict[str, Any]] = []
        audit_entries: list[DeduplicationAuditEntry] = []
        groups_by_key: dict[tuple[str, str], DuplicateGroup] = {}

        exact_dups = 0
        norm_dups = 0
        near_dups = 0

        for idx, raw_record in enumerate(records, start=1):
            original = dict(raw_record)
            rec_id = str(original.get("record_id") or f"row-{idx}")

            # 1. Exact duplicate check (canonical JSON excluding record_id when other fields exist)
            content_for_exact = {k: v for k, v in original.items() if k != "record_id"}
            if not content_for_exact:
                content_for_exact = original
            exact_fields = sorted(content_for_exact.keys())
            exact_hash = _sha256_text(_canonical_json(content_for_exact))

            if exact_hash in exact_seen:
                canonical_id, matching_fields = exact_seen[exact_hash]
                exact_dups += 1
                reason = f"Exact canonical JSON SHA-256 match with record {canonical_id!r}"
                rejected.append(
                    {
                        "record_id": rec_id,
                        "canonical_record_id": canonical_id,
                        "detection_method": "exact_hash",
                        "matching_fields": matching_fields,
                        "reason": reason,
                        "record": original,
                    }
                )
                audit_entries.append(
                    DeduplicationAuditEntry(
                        record_id=rec_id,
                        canonical_record_id=canonical_id,
                        detection_method="exact_hash",
                        matching_fields=matching_fields,
                        similarity_score=1.0,
                        action="quarantined_duplicate",
                        reason=reason,
                    )
                )
                gkey = ("exact_hash", canonical_id)
                if gkey not in groups_by_key:
                    groups_by_key[gkey] = DuplicateGroup(
                        group_id=f"exact-{canonical_id}",
                        canonical_record_id=canonical_id,
                        duplicate_record_ids=[],
                        detection_method="exact_hash",
                        matching_fields=matching_fields,
                        similarity_score=1.0,
                        action="quarantined_duplicate",
                    )
                groups_by_key[gkey].duplicate_record_ids.append(rec_id)
                continue

            # 2. Normalized text duplicate check
            norm_hash: str | None = None
            norm_fields: list[str] = []
            norm_text_joined = ""
            if cfg.normalize_text:
                target_fields = (
                    list(cfg.comparison_fields)
                    if cfg.comparison_fields
                    else sorted(
                        k
                        for k, v in original.items()
                        if isinstance(v, str) and k not in ("record_id", "origin")
                    )
                )
                norm_payload: dict[str, str] = {}
                for fname in target_fields:
                    val = original.get(fname)
                    if isinstance(val, str):
                        norm_payload[fname] = _normalize_text(
                            val, case_sensitive=cfg.case_sensitive
                        )
                if norm_payload:
                    norm_fields = sorted(norm_payload.keys())
                    norm_text_joined = " ".join(norm_payload[f] for f in norm_fields)
                    norm_hash = _sha256_text(_canonical_json(norm_payload))

            if norm_hash is not None and norm_hash in norm_seen:
                canonical_id, matching_fields = norm_seen[norm_hash]
                norm_dups += 1
                reason = f"Normalized text match with record {canonical_id!r}"
                rejected.append(
                    {
                        "record_id": rec_id,
                        "canonical_record_id": canonical_id,
                        "detection_method": "normalized_text",
                        "matching_fields": matching_fields,
                        "reason": reason,
                        "record": original,
                    }
                )
                audit_entries.append(
                    DeduplicationAuditEntry(
                        record_id=rec_id,
                        canonical_record_id=canonical_id,
                        detection_method="normalized_text",
                        matching_fields=matching_fields,
                        similarity_score=1.0,
                        action="quarantined_duplicate",
                        reason=reason,
                    )
                )
                gkey = ("normalized_text", canonical_id)
                if gkey not in groups_by_key:
                    groups_by_key[gkey] = DuplicateGroup(
                        group_id=f"norm-{canonical_id}",
                        canonical_record_id=canonical_id,
                        duplicate_record_ids=[],
                        detection_method="normalized_text",
                        matching_fields=matching_fields,
                        similarity_score=1.0,
                        action="quarantined_duplicate",
                    )
                groups_by_key[gkey].duplicate_record_ids.append(rec_id)
                continue

            # Record is canonical for exact and normalized signatures
            exact_seen[exact_hash] = (rec_id, exact_fields)
            if norm_hash is not None:
                norm_seen[norm_hash] = (rec_id, norm_fields)

            # 3. Optional near-duplicate detection (never silently deletes)
            if cfg.near_duplicate_enabled and norm_text_joined:
                tokens = _tokenize(norm_text_joined)
                for canon_id, canon_tokens, canon_fields in accepted_tokens:
                    sim = round(_jaccard_similarity(tokens, canon_tokens), 4)
                    if sim >= cfg.near_duplicate_threshold:
                        near_dups += 1
                        reason = (
                            f"Potential near-duplicate of {canon_id!r} "
                            f"(Jaccard similarity={sim:.4f} >= {cfg.near_duplicate_threshold:.2f})"
                        )
                        audit_entries.append(
                            DeduplicationAuditEntry(
                                record_id=rec_id,
                                canonical_record_id=canon_id,
                                detection_method="near_duplicate",
                                matching_fields=canon_fields,
                                similarity_score=sim,
                                action="flagged_near_duplicate",
                                reason=reason,
                            )
                        )
                        gkey = ("near_duplicate", canon_id)
                        if gkey not in groups_by_key:
                            groups_by_key[gkey] = DuplicateGroup(
                                group_id=f"near-{canon_id}",
                                canonical_record_id=canon_id,
                                duplicate_record_ids=[],
                                detection_method="near_duplicate",
                                matching_fields=canon_fields,
                                similarity_score=sim,
                                action="flagged_near_duplicate",
                            )
                        groups_by_key[gkey].duplicate_record_ids.append(rec_id)
                        break
                accepted_tokens.append((rec_id, tokens, norm_fields))

            accepted.append(original)

        rejected_count = exact_dups + norm_dups
        accepted_count = len(accepted)
        dup_pct = round((rejected_count / input_count) * 100.0, 2) if input_count else 0.0
        method_counts: dict[str, int] = {}
        if exact_dups:
            method_counts["exact_hash"] = exact_dups
        if norm_dups:
            method_counts["normalized_text"] = norm_dups
        if near_dups:
            method_counts["near_duplicate"] = near_dups

        return DeduplicationReport(
            workflow_id=workflow_id,
            project_id=project_id,
            dataset_name=dataset_name,
            generated_at=generated_at,
            config=cfg,
            metrics=DeduplicationMetrics(
                input_record_count=input_count,
                unique_record_count=accepted_count,
                exact_duplicate_count=exact_dups,
                normalized_duplicate_count=norm_dups,
                near_duplicate_candidate_count=near_dups,
                rejected_duplicate_count=rejected_count,
                accepted_record_count=accepted_count,
                duplicate_percentage=dup_pct,
                detection_method_counts=method_counts,
            ),
            duplicate_groups=list(groups_by_key.values()),
            rejected_records=rejected,
            audit_entries=audit_entries,
            accepted_records=accepted,
            engine_version=self.ENGINE_VERSION,
        )

    @staticmethod
    def persist_report(
        storage: StorageService,
        project_slug: str,
        report: DeduplicationReport,
    ) -> dict[str, str]:
        """Persist rejected duplicates, deduplication report, and audit trail idempotently."""
        rejected_lines = "\n".join(
            json.dumps(item, ensure_ascii=False, sort_keys=True)
            for item in report.rejected_records
        )
        if rejected_lines:
            rejected_lines += "\n"

        prefix = workflow_artifact_prefix(report.workflow_id)
        rejected_rel = f"{prefix}03_generation/rejected/duplicate_records.jsonl"
        report_rel = f"{prefix}04_quality/deduplication_report.json"
        audit_rel = f"{prefix}06_audit/deduplication_audit.json"

        storage.save_file(project_slug, rejected_rel, rejected_lines, overwrite=True)

        summary_payload = report.model_dump(exclude={"accepted_records", "rejected_records"})
        storage.save_file(
            project_slug,
            report_rel,
            json.dumps(summary_payload, indent=2, ensure_ascii=False),
            overwrite=True,
        )
        audit_payload = {
            "workflow_id": report.workflow_id,
            "project_id": report.project_id,
            "dataset_name": report.dataset_name,
            "generated_at": report.generated_at,
            "metrics": report.metrics.model_dump(),
            "audit_entries": [entry.model_dump() for entry in report.audit_entries],
        }
        storage.save_file(
            project_slug,
            audit_rel,
            json.dumps(audit_payload, indent=2, ensure_ascii=False),
            overwrite=True,
        )
        return {
            "rejected_duplicates": rejected_rel,
            "deduplication_report": report_rel,
            "deduplication_audit": audit_rel,
        }

