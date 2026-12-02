# Production Deployment & Cloud Readiness Guide

## 1. Local-First Default vs Optional Cloud Providers

ADB runs **local-first by default** (`DATABASE_PROVIDER=sqlite`, `STORAGE_PROVIDER=local`, `CHECKPOINT_PROVIDER=sqlite`, `RATE_LIMIT_BACKEND=memory`) without requiring PostgreSQL, S3/MinIO, Redis, or Docker.

### Supported Combinations

| Component | Local-First Default | Optional Cloud / Production |
| --- | --- | --- |
| Application Database | `sqlite` (`projects/adb.db`) | `postgresql` (`postgresql://` / `postgresql+psycopg://` via `psycopg[binary]`) |
| Workflow Checkpoints | `sqlite` (`projects/adb_checkpoints.sqlite` with `BEGIN IMMEDIATE` fencing) | Not yet supported on PostgreSQL in Phase 4 |
| Dataset Storage | `local` (`projects/`) | `s3` (AWS S3 or MinIO via `boto3` + `S3Storage`) |
| Dataset Export Engine | `LocalStorage` (atomic POSIX `os.link` / `os.replace` reservation + lease) | **Restricted to `LocalStorage`** (fails closed on `S3Storage`) |
| API Rate Limiting | `memory` (`InMemoryRateLimiter`) | `redis` (`RedisRateLimiter` via `redis`, required when `MULTI_INSTANCE_MODE=true`) |

### Explicitly Unsupported Combinations (Fail-Closed at Startup / Boundary)

1. `CHECKPOINT_PROVIDER=postgresql`: Rejected at startup (`Settings.validate_runtime_configuration()` and `WorkflowWorker.__init__()`).
2. `DATABASE_PROVIDER=postgresql` + `CHECKPOINT_PROVIDER=sqlite` when `APP_ENV=production` or `MULTI_INSTANCE_MODE=true`: Rejected at startup so a multi-instance/production PostgreSQL deployment never silently uses a local SQLite checkpoint file.
3. `MULTI_INSTANCE_MODE=true` + `RATE_LIMIT_BACKEND=memory` (when `RATE_LIMIT_ENABLED=true`): Rejected at startup.
4. `APP_ENV=production` + `CORS_ORIGINS=*`: Rejected at startup when credentials are enabled.
5. `ExportService` on `STORAGE_PROVIDER=s3`: Fails closed with `ExportEngineError` because Phase 3 atomic export reservation/lease recovery requires `LocalStorage` POSIX primitives.

---

## 2. Observability

### Request Correlation & Telemetry
- Middleware in `backend/app/main.py` validates incoming `X-Request-ID` headers (`^[A-Za-z0-9._-]{1,64}$`) or generates a UUID4 hex ID, returns `X-Request-ID` in every response, and binds `request_id_var` so `JsonFormatter` includes `request_id` in structured logs.
- Logs record `method`, route template (`route`), `status_code`, `duration_ms`, and `request_id`. API keys, `Authorization` headers, request bodies, prompts, and dataset records are never logged.

### Health & Metrics Endpoints
- `GET /health` & `GET /api/v1/health`: Fast liveness check (no database or storage I/O).
- `GET /ready` & `GET /api/v1/ready`: Readiness probe checking database (`SELECT 1`) and configured storage (`LocalStorage` root or `S3Storage.check_connectivity()`), returning HTTP `503` when degraded.
- `GET /system/health` & `GET /api/v1/system/health`: Detailed system health response (`status`, `database_ok`, `storage_ok`).
- `GET /metrics` & `GET /api/v1/metrics`: Prometheus exposition format (controlled by `METRICS_ENABLED=true`; returns HTTP `404` when disabled, or HTTP `501` if optional `prometheus-client` is not installed) with low-cardinality metrics (`adb_http_requests_total`, `adb_http_request_duration_seconds`, `adb_workflows_total`, `adb_worker_failures_total`, `adb_storage_failures_total`).

---

## 3. Rate Limiting

- Configured via `RATE_LIMIT_ENABLED`, `RATE_LIMIT_BACKEND` (`memory` or `redis`), `RATE_LIMIT_WINDOW_SECONDS`, `RATE_LIMIT_DEFAULT_REQUESTS`, `RATE_LIMIT_LLM_REQUESTS`, `RATE_LIMIT_WORKFLOW_REQUESTS`, `RATE_LIMIT_ARTIFACT_REQUESTS`, `REDIS_URL`, and `TRUSTED_PROXY_HOSTS`.
- Excludes `/health`, `/ready`, `/metrics`, and `/api/v1/{health,ready,metrics}`.
- Returns HTTP `429` (`{"detail": ..., "error_code": "rate_limit_exceeded", "retry_after_seconds": ...}`) with `Retry-After`, `X-RateLimit-Limit`, and `X-RateLimit-Remaining` headers.
- Client IP keys are SHA-256 hashed (`derive_client_key_hash`) and `X-Forwarded-For` is only honored when the peer IP is in `TRUSTED_PROXY_HOSTS`.
- Redis backend errors fail closed with HTTP `503` (`rate_limit_backend_unavailable`).

---

## 4. Docker & Compose Operations

### Build & Start (Local-First SQLite + LocalStorage)
```bash
docker compose build
docker compose up -d
```

### Start with Optional Infrastructure Profiles (`postgres`, `s3`, `redis`, or `cloud`)
Provide required passwords/credentials in `.env` (never commit `.env`). The `frontend` container uses same-origin `/api/v1/...` routing through Nginx on port `8080`, while `backend:8000` remains internal to the Compose network. The `s3`/`cloud` profile includes a one-shot `minio-init` service that provisions `${S3_BUCKET:-adb-datasets}` once MinIO is healthy, and `backend/scripts/entrypoint.sh` waits for PostgreSQL/Redis readiness when enabled:
```bash
docker compose --profile cloud up -d
```

### Operational Commands
```bash
# View logs
docker compose logs -f backend frontend

# Run database migrations manually (one-shot, no replica race)
docker compose run --rm migrate

# Check liveness and readiness
curl -sf http://127.0.0.1:8000/health
curl -sf http://127.0.0.1:8000/ready

# Stop services (preserving persistent volumes)
docker compose down
```

### Backup & Restore (Local SQLite + Projects)
```bash
# Backup SQLite DB and project artifacts
sqlite3 projects/adb.db ".backup 'backup_adb.db'"
tar -czf adb_projects_backup.tar.gz projects/

# Restore
tar -xzf adb_projects_backup.tar.gz
```

