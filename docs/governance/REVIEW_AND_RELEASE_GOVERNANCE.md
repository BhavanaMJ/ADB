# Review and Release Governance (Phase 6)

## 1. Purpose and Authority Model

Phase 6 establishes whether an immutable dataset export version (`07_packaging/v{N}/`) is eligible for internal governance approval and release for a specific **intended use** (`internal_evaluation`, `non_commercial_research`, `commercial_use`, `redistribution`).

- **Human Authority:** AI outputs, metadata labels, and imported ChatGPT review results never grant legal, copyright, commercial-use, redistribution, or release approval.
- **No Legal Certification:** ADB release approval records internal process, evidence verification, and operator review only. ADB does not provide legal certification.
- **No Automatic Publication:** Release approval creates an immutable local governance snapshot; it does not publish datasets to external marketplaces (Hugging Face, Kaggle, etc.).

## 2. Review Lifecycle

1. **Case Creation (`POST /api/v1/reviews`):** Bound to `(project_id, workflow_run_id, export_version, export_digest, manifest_checksum, dataset_checksum, intended_use)`. Idempotent for the same export identity unless `force_new_cycle=true` is requested (which marks the prior non-approved case `superseded`).
2. **Evidence Verification (`GET /api/v1/reviews/{id}/evidence`):** `EvidenceCollector` verifies `export_manifest.json`, every exported file's SHA-256 and byte size, dataset card, schema, validation report, benchmark report, provenance manifests, and **only** the `AcquiredSourceItem` records referenced by the export.
3. **Quality Review (`POST /api/v1/reviews/{id}/quality-decision`):** Supports `approved`, `changes_requested` (rationale required), `rejected` (rationale required), and `not_applicable`. Approval is blocked if mandatory validation failed or is missing, or if unresolved critical ChatGPT findings remain.
4. **ChatGPT Finding Dispositions (`POST /api/v1/reviews/{id}/chatgpt-dispositions`):** Operators explicitly record `accepted`, `rejected`, or `changes_requested` on imported findings. Imported `APPROVED` JSON never auto-approves a review case.
5. **Per-Source Rights Review (`POST /api/v1/reviews/{id}/rights-decisions`):** Tracks separate `commercial_use_decision` and `redistribution_decision` (`pending`, `approved_with_conditions`, `restricted`, `rejected`, `uncertain`) plus `attribution_requirements` and `rationale` while preserving original reported metadata.

## 3. Release Gate Rules

`ReleaseGateEngine` evaluates 7 server-side gates (`passed`, `blocked`, `needs_review`, `not_applicable`):

1. **`evidence_integrity`:** Blocked if manifest/file checksums fail, files are tampered/missing, or mandatory reports (`validation_report`, `dataset_card`) are missing.
2. **`quality`:** Blocked on failed validation, unresolved critical ChatGPT findings, or `rejected`/`changes_requested` quality decision; `needs_review` if pending.
3. **`provenance`:** Blocked if any export-referenced source item lacks verified provenance SHA-256 or if synthetic records declare upstream source dependencies without verified provenance.
4. **`commercial_use`:** Independent of redistribution. `not_applicable` for synthetic-only datasets with no upstream dependency; blocked if conflicting license evidence exists or commercial use is `rejected`/`restricted`/`uncertain` for `commercial_use` intent.
5. **`redistribution`:** Independent of commercial use. Evaluated identically on `redistribution_decision`.
6. **`attribution`:** Requires creator metadata or explicit `attribution_requirements` for acquired sources when `intended_use` is non-internal.
7. **`human_approval`:** Requires explicit operator `release_approval` decision.

## 4. Immutable Release Snapshots & Withdrawal

- **Path:** `workflows/{workflow_id}/08_governance/releases/v{export_version}/release_{intended_use}.json`
- **Format:** Canonical JSON (`sort_keys=True`) with SHA-256 persisted in `release_records.snapshot_sha256` and re-verified on `GET /api/v1/releases/{id}`.
- **Concurrency & Idempotency:** Enforced by `UniqueConstraint("project_id", "workflow_run_id", "export_version", "export_digest", "intended_use")` and create-only `overwrite=False` writes. DB rollback deletes any newly written snapshot.
- **Withdrawal (`POST /api/v1/releases/{id}/withdraw`):** Marks `release_decision="withdrawn"` and appends an `AuditEvent` without deleting the original snapshot or evidence.

## 5. Known Limitations

- **Operator Identity:** ADB does not yet implement multi-user authentication; `operator_id` is an operator-supplied audit label, not a cryptographically authenticated identity.
- **Storage Backend:** Immutable governance snapshots fail closed (`503`) on `S3Storage` or other backends without POSIX atomic create-only guarantees; `LocalStorage` is required.

