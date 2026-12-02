# Governance & Release API Reference (Phase 6)

All endpoints are mounted under `/api/v1`.

| Method | Path | Purpose |
| :--- | :--- | :--- |
| `POST` | `/api/v1/reviews` | Create or idempotently retrieve a review case bound to an immutable export version |
| `GET` | `/api/v1/reviews` | List review cases (`project_id`, `workflow_run_id`, `review_status` filters) |
| `GET` | `/api/v1/reviews/{review_id}` | Retrieve review case summary, decisions, rights reviews, and current blockers |
| `GET` | `/api/v1/reviews/{review_id}/evidence` | Retrieve cryptographically verified export, quality, and provenance evidence |
| `POST` | `/api/v1/reviews/{review_id}/quality-decision` | Record an append-only quality review decision |
| `POST` | `/api/v1/reviews/{review_id}/rights-decisions` | Record per-source commercial-use and redistribution decisions |
| `POST` | `/api/v1/reviews/{review_id}/chatgpt-dispositions` | Record operator disposition on an imported ChatGPT finding |
| `GET` | `/api/v1/reviews/{review_id}/gates` | Evaluate all 7 release gates server-side |
| `POST` | `/api/v1/reviews/{review_id}/release-approval` | Record explicit release approval and freeze an immutable release snapshot |
| `GET` | `/api/v1/reviews/{review_id}/audit` | Retrieve append-only governance audit events (read-only; no mutation endpoints) |
| `GET` | `/api/v1/releases` | List release records (`project_id`, `workflow_run_id` filters) |
| `GET` | `/api/v1/releases/{release_id}` | Retrieve a release record and verify its snapshot SHA-256 |
| `POST` | `/api/v1/releases/{release_id}/withdraw` | Withdraw a release without deleting the original snapshot or evidence |

