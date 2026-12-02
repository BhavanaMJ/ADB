# Data Acquisition & Provenance Engine (Phase 5)

## 1. Supported Providers

| Provider ID | Source | Capabilities | Auth |
| --- | --- | --- | --- |
| `openverse` | Openverse v1 API (`https://api.openverse.org/v1/`) | Image & audio search, license filter, pagination | Optional `OPENVERSE_API_KEY` env var |
| `wikimedia` | Wikimedia Commons MediaWiki API (`https://commons.wikimedia.org/w/api.php`) | File namespace search (`imageinfo`, `extmetadata`), pagination | None required (`WIKIMEDIA_USER_AGENT` header) |
| `local_import` | User-uploaded CSV, JSON, JSONL, optional Parquet | Content/magic-byte validation, malformed-row reporting, SHA-256 | Local upload |

## 2. Search → Preview → Select → Acquire → Verify → Review Lifecycle

1. **Search (`POST /api/v1/projects/{project_id}/acquisition/search`):** Queries the selected provider with bounded `page_size` (`ACQUISITION_MAX_SEARCH_RESULTS=50`) and persists a preview session (`01_research/acquisitions/searches/{search_id}.json`) without downloading original media.
2. **Preview:** Displays title, creator, provider, source link, reported license, and explicit warnings when license metadata is missing, unknown, or conflicting.
3. **Select & Acquire (`POST /api/v1/projects/{project_id}/acquisition/runs`):** Downloads **only** explicitly selected items, enforces `ACQUISITION_MAX_SELECTED_ITEMS` (25), `ACQUISITION_MAX_ITEM_BYTES` (25 MiB), `ACQUISITION_MAX_TOTAL_BYTES` (100 MiB), allowed media types, and duplicate detection by `(provider, provider_item_id)` or `sha256`.
4. **Verify & Provenance:** Streams each download through `SafeHttpDownloader`, computes SHA-256, writes immutable per-item `{item_id}.provenance.json` and run-level `provenance_manifest.json` under `01_research/acquisitions/{run_id}/`, and persists `AcquisitionRun` + `AcquiredSourceItem` rows.

## 3. Security Controls (`app/acquisition/security.py`)

- **SSRF Protection (`validate_download_url`):** HTTPS-only by default, explicit per-provider host allowlist, rejects embedded URL credentials, resolves DNS and blocks loopback, private, link-local, multicast, reserved, and cloud metadata IPs (`169.254.169.254`, etc.).
- **Redirect & Header Hardening:** Manual redirect loop bounded by `ACQUISITION_MAX_REDIRECTS` (3), re-validating every redirect target and stripping `Authorization` headers across host changes.
- **Bounded Streaming:** Enforces connect/read/total timeouts, `Content-Type` allowlist, declared `Content-Length` + streaming byte cap, temp-file atomic writes, and temp-file cleanup on failure.
- **Local Import (`app/acquisition/importer.py`):** Rejects path traversal, archives (`PK`, gzip, bzip2, xz, rar), executables (`ELF`, `MZ`), invalid UTF-8, oversized files/rows, and overwrites without `confirm_overwrite=true`.

## 4. License Evidence Semantics (Not Legal Advice)

- `reported`: Source explicitly reported a license identifier or URL. Conservative informational summaries are attached (e.g., CC0, CC BY, CC BY-SA, CC BY-NC, CC BY-ND), **never** legal clearance.
- `unknown`: No usable license metadata was supplied (also used for local imports).
- `conflicting`: Reported license identifier contradicts the license URL.
- `not_applicable`: Operation does not carry a license field.
- **Fail-Closed Gates:** Every acquired/imported item keeps `rights_review_required=true`, `commercial_ready=false`, and `release_ready=false` until human review and release approval gates pass.

## 5. Adding Another Provider

1. Subclass `SourceProvider` in `backend/app/acquisition/providers/`.
2. Implement `descriptor()`, `allowed_download_hosts()`, and `search(request)`.
3. Register the provider in `build_provider_registry()` (`backend/app/acquisition/providers/registry.py`).

## 6. Known Limitations

- Live external API calls to Openverse and Wikimedia Commons are subject to upstream availability and rate limits; automated tests use `httpx.MockTransport` and mocked DNS resolvers.
- No autonomous background crawling or arbitrary URL scraping is implemented.
- Reported licenses are informational provenance only and are **not** legally verified.

