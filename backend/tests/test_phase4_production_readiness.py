"""Phase 4 tests: PostgreSQL config, S3Storage, observability, rate limiting, and validation."""

import hashlib
import io
import json
import logging
import os
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from app.core.config import Settings
from app.core.logging import JsonFormatter, request_id_var, sanitize_request_id
from app.core.rate_limit import (
    InMemoryRateLimiter,
    RateLimitBackendError,
    RedisRateLimiter,
    build_rate_limiter,
)
from app.database.session import create_db_engine, normalize_database_url
from app.exporting.exceptions import ExportEngineError
from app.exporting.export_service import ExportService
from app.main import create_app
from app.registries import SchemaRegistry
from app.services.project_service import ProjectService
from app.storage import (
    FileAlreadyExistsError,
    FileNotFoundStorageError,
    PathTraversalError,
    S3Storage,
    StorageError,
    StoragePermissionError,
    StorageService,
    WorkspaceDeletionNotConfirmedError,
)
from tests.auth_helpers import authenticate_client_as_admin
from worker import WorkflowWorker

# ---------------------------------------------------------------------------
# Helpers: In-memory Fake S3 Client & Fake Redis Client
# ---------------------------------------------------------------------------


class _FakeBody:
    def __init__(self, data: bytes) -> None:
        self._data = data

    def read(self) -> bytes:
        return self._data

    def iter_chunks(self, chunk_size: int = 65536) -> Any:
        for idx in range(0, len(self._data), chunk_size):
            yield self._data[idx : idx + chunk_size]


class _FakeClientError(Exception):
    def __init__(self, code: str, status: int) -> None:
        super().__init__(code)
        self.response = {"Error": {"Code": code}, "ResponseMetadata": {"HTTPStatusCode": status}}


class FakeS3Client:
    """Thread-safe in-memory fake S3 client supporting MinIO/S3 operations."""

    def __init__(self, *, bucket: str = "adb-test") -> None:
        self._bucket = bucket
        self._lock = threading.Lock()
        self._objects: dict[str, tuple[bytes, dict[str, str], datetime]] = {}
        self.fail_on_operation: str | None = None
        self.permission_denied: bool = False
        self.fail_on_delete_at_call: int | None = None
        self.delete_call_count: int = 0
        self.fail_on_copy_at_call: int | None = None
        self.copy_call_count: int = 0
        self.fail_on_restore_copy: bool = False

    def _check_access(self, bucket: str, op: str) -> None:
        if self.permission_denied:
            raise _FakeClientError("AccessDenied", 403)
        if self.fail_on_operation == op:
            raise _FakeClientError("InternalError", 500)
        if bucket != self._bucket:
            raise _FakeClientError("NoSuchBucket", 404)

    def head_bucket(self, *, Bucket: str) -> dict[str, Any]:  # noqa: N803
        self._check_access(Bucket, "head_bucket")
        return {}

    def put_object(
        self,
        *,
        Bucket: str,  # noqa: N803
        Key: str,  # noqa: N803
        Body: bytes,  # noqa: N803
        Metadata: dict[str, str] | None = None,  # noqa: N803
        ContentType: str | None = None,  # noqa: N803, ARG002
        IfNoneMatch: str | None = None,  # noqa: N803
    ) -> dict[str, Any]:
        self._check_access(Bucket, "put_object")
        with self._lock:
            if IfNoneMatch == "*" and Key in self._objects:
                raise _FakeClientError("PreconditionFailed", 412)
            self._objects[Key] = (bytes(Body), dict(Metadata or {}), datetime.now(timezone.utc))
        return {}

    def upload_fileobj(
        self,
        fileobj: io.BytesIO,
        bucket: str,
        key: str,
        ExtraArgs: dict[str, Any] | None = None,  # noqa: N803
    ) -> None:
        self._check_access(bucket, "upload_fileobj")
        meta = dict((ExtraArgs or {}).get("Metadata", {}))
        self.put_object(Bucket=bucket, Key=key, Body=fileobj.read(), Metadata=meta)

    def head_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        self._check_access(Bucket, "head_object")
        with self._lock:
            if Key not in self._objects:
                raise _FakeClientError("NoSuchKey", 404)
            data, meta, mod = self._objects[Key]
        return {"ContentLength": len(data), "Metadata": meta, "LastModified": mod}

    def get_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        self._check_access(Bucket, "get_object")
        with self._lock:
            if Key not in self._objects:
                raise _FakeClientError("NoSuchKey", 404)
            data, meta, mod = self._objects[Key]
        return {"Body": _FakeBody(data), "Metadata": meta, "LastModified": mod}

    def delete_object(self, *, Bucket: str, Key: str) -> dict[str, Any]:  # noqa: N803
        self._check_access(Bucket, "delete_object")
        self.delete_call_count += 1
        if self.fail_on_delete_at_call == self.delete_call_count:
            raise _FakeClientError("InternalError", 500)
        with self._lock:
            self._objects.pop(Key, None)
        return {}

    def copy_object(
        self,
        *,
        Bucket: str,  # noqa: N803
        CopySource: dict[str, str],  # noqa: N803
        Key: str,  # noqa: N803
    ) -> dict[str, Any]:
        self._check_access(Bucket, "copy_object")
        src_key = CopySource["Key"]
        self.copy_call_count += 1
        if self.fail_on_copy_at_call == self.copy_call_count:
            raise _FakeClientError("InternalError", 500)
        if self.fail_on_restore_copy and "_archived/" in src_key:
            raise _FakeClientError("InternalError", 500)
        with self._lock:
            if src_key not in self._objects:
                raise _FakeClientError("NoSuchKey", 404)
            data, meta, _ = self._objects[src_key]
            self._objects[Key] = (data, dict(meta), datetime.now(timezone.utc))
        return {}

    def list_objects_v2(
        self,
        *,
        Bucket: str,  # noqa: N803
        Prefix: str = "",  # noqa: N803
        ContinuationToken: str | None = None,  # noqa: N803, ARG002
    ) -> dict[str, Any]:
        self._check_access(Bucket, "list_objects_v2")
        with self._lock:
            contents = [
                {"Key": k, "Size": len(v[0]), "LastModified": v[2]}
                for k, v in sorted(self._objects.items())
                if k.startswith(Prefix)
            ]
        return {"Contents": contents, "IsTruncated": False}


class FakeRedisClient:
    """In-memory fake Redis client supporting eval() for fixed-window rate limiting."""

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}
        self.fail = False

    def eval(self, _script: str, _numkeys: int, key: str, window_seconds: int) -> list[int]:
        if self.fail:
            raise ConnectionError("Redis unavailable")
        val = self._counts.get(key, 0) + 1
        self._counts[key] = val
        return [val, int(window_seconds)]


# ---------------------------------------------------------------------------
# Workstream A: Database, PostgreSQL Config, & Checkpoint Guard Tests
# ---------------------------------------------------------------------------


def test_database_url_normalization_and_sqlite_engine(tmp_path: Path) -> None:
    """SQLite remains default with FK enforcement; PostgreSQL URLs normalize to psycopg."""
    db_file = tmp_path / "nested" / "test.db"
    engine = create_db_engine(f"sqlite:///{db_file}")
    with engine.connect() as conn:
        fk = conn.execute(text("PRAGMA foreign_keys")).scalar_one()
        assert fk == 1
    engine.dispose()

    assert normalize_database_url("postgresql://u:p@localhost:5432/adb") == (
        "postgresql+psycopg://u:p@localhost:5432/adb"
    )
    pg_settings = Settings(
        database_provider="postgresql",
        database_url="postgresql://adb:secret@localhost:5432/adb",
        database_pool_size=5,
        database_max_overflow=10,
    )
    pg_engine = create_db_engine(pg_settings.resolved_database_url, settings=pg_settings)
    assert pg_engine.dialect.name == "postgresql"
    assert pg_engine.pool.size() == 5  # type: ignore[attr-defined]
    pg_engine.dispose()


def test_unsupported_checkpoint_and_production_config_rejected(tmp_path: Path) -> None:
    """Unsupported checkpoint/DB/CORS/rate-limit combinations fail closed."""
    with pytest.raises(ValueError, match="checkpoint_provider='postgresql' is not supported"):
        Settings(checkpoint_provider="postgresql").validate_runtime_configuration()

    with pytest.raises(ValueError, match="cannot silently use local SQLite checkpoints"):
        Settings(
            app_env="production",
            database_provider="postgresql",
            database_url="postgresql://adb:pw@db:5432/adb",
            checkpoint_provider="sqlite",
            rate_limit_backend="redis",
            redis_url="redis://redis:6379/0",
            auth_cookie_secure=True,
        ).validate_runtime_configuration()

    with pytest.raises(ValueError, match="Wildcard CORS"):
        Settings(app_env="production", cors_origins="*").validate_runtime_configuration()

    with pytest.raises(ValueError, match="s3_bucket is required"):
        Settings(storage_provider="s3", s3_bucket="").validate_runtime_configuration()

    with pytest.raises(ValueError, match="In-memory rate limiting is not safe"):
        Settings(
            multi_instance_mode=True, rate_limit_backend="memory"
        ).validate_runtime_configuration()

    # Worker also enforces checkpoint guard directly
    bad_pg_worker_settings = Settings(
        adb_workspace_root=tmp_path,
        app_env="production",
        database_provider="postgresql",
        database_url="postgresql://adb:pw@db:5432/adb",
        checkpoint_provider="sqlite",
    )
    with pytest.raises(ValueError, match="Unsupported production configuration"):
        WorkflowWorker(settings=bad_pg_worker_settings, enable_polling=False)


@pytest.mark.skipif(
    not os.environ.get("ADB_TEST_POSTGRES_URL"),
    reason="ADB_TEST_POSTGRES_URL not configured",
)
def test_postgresql_integration_smoke() -> None:
    """Optional real PostgreSQL integration test when ADB_TEST_POSTGRES_URL is set."""
    pg_url = os.environ["ADB_TEST_POSTGRES_URL"]
    engine = create_db_engine(pg_url)
    with engine.connect() as conn:
        assert conn.execute(text("SELECT 1")).scalar_one() == 1
    engine.dispose()


# ---------------------------------------------------------------------------
# Workstream B: S3Storage Adapter, Export Safety, & Deletion Compensation
# ---------------------------------------------------------------------------


def test_s3_storage_crud_isolation_checksum_large_file_and_errors(tmp_path: Path) -> None:
    """S3Storage implements full StorageBackend contract with strict prefix isolation."""
    fake = FakeS3Client(bucket="adb-test")
    s3 = S3Storage(bucket="adb-test", prefix="adb", client=fake)
    svc = StorageService(s3)

    ws_a = svc.create_project_workspace("proj-a")
    ws_b = svc.create_project_workspace("proj-b")
    assert ws_a.workspace_path == "s3://adb-test/adb/proj-a/"
    assert ws_b.workspace_path == "s3://adb-test/adb/proj-b/"

    # Save, overwrite rules, read, checksum, list, cross-project isolation
    meta = svc.save_file("proj-a", "01_raw/data.jsonl", b'{"a":1}\n', overwrite=False)
    assert meta.sha256 == hashlib.sha256(b'{"a":1}\n').hexdigest()
    assert svc.read_file("proj-a", "01_raw/data.jsonl") == b'{"a":1}\n'
    with pytest.raises(FileAlreadyExistsError):
        svc.save_file("proj-a", "01_raw/data.jsonl", b"new", overwrite=False)

    assert len(svc.list_files("proj-a")) == 1
    assert len(svc.list_files("proj-b")) == 0
    with pytest.raises(FileNotFoundStorageError):
        svc.read_file("proj-b", "01_raw/data.jsonl")

    # Path traversal blocked
    with pytest.raises(PathTraversalError):
        svc.read_file("proj-a", "../proj-b/01_raw/data.jsonl")

    # Large file streaming (>5MB triggers upload_fileobj)
    big = b"x" * (5 * 1024 * 1024 + 1024)
    big_meta = svc.save_file("proj-a", "07_packaging/big.bin", big, overwrite=True)
    assert big_meta.size_bytes == len(big)
    assert (
        s3.calculate_checksum("proj-a", "07_packaging/big.bin") == hashlib.sha256(big).hexdigest()
    )
    usage = svc.get_project_storage_usage("proj-a")
    assert usage.exists is True
    assert usage.file_count == 2

    # Permission error mapping
    fake.permission_denied = True
    with pytest.raises(StoragePermissionError):
        svc.read_file("proj-a", "01_raw/data.jsonl")
    fake.permission_denied = False

    # ExportService fails closed on S3Storage
    schema = SchemaRegistry(Settings().resolved_schemas_dir).load_schema("qa-pairs")
    with pytest.raises(ExportEngineError, match="LocalStorage"):
        ExportService().export_dataset(
            storage=svc,
            project_id="p1",
            project_slug="proj-a",
            workflow_id="wf-1",
            dataset_name="S3Blocked",
            dataset_type="qa-pairs",
            schema=schema,
            records=[{"question": "Q", "answer": "A"}],  # type: ignore[arg-type]
        )

    # Deletion requires confirm or archive; DB commit failure restores staged S3 objects
    with pytest.raises(WorkspaceDeletionNotConfirmedError):
        s3.delete_project_workspace("proj-a", confirm=False, archive=False)

    db_engine = create_db_engine(f"sqlite:///{tmp_path / 's3_del.db'}")
    from app.database.base import Base

    Base.metadata.create_all(db_engine)
    from sqlalchemy.orm import sessionmaker

    session_factory = sessionmaker(bind=db_engine, autoflush=False, autocommit=False)
    with session_factory() as db:
        proj_svc = ProjectService(db=db, storage=svc)
        from app.api.schemas import ProjectCreateRequest

        created = proj_svc.create_project(ProjectCreateRequest(name="Proj A", category="qa"))
        # Re-seed file under created.slug ("proj-a") to verify restoration on DB commit failure
        svc.save_file(created.slug, "01_raw/data.jsonl", b'{"a":1}\n', overwrite=True)
        # Simulate DB commit failure after staging
        original_commit = db.commit
        db.commit = lambda: (_ for _ in ()).throw(RuntimeError("db failure"))  # type: ignore[method-assign]
        with pytest.raises(RuntimeError, match="db failure"):
            proj_svc.delete_project(created.id, confirm=True)
        db.commit = original_commit  # type: ignore[method-assign]
        # Restored!
        assert svc.read_file("proj-a", "01_raw/data.jsonl") == b'{"a":1}\n'
    db_engine.dispose()

    # Partial copy failure during staging leaves originals intact
    fake.fail_on_operation = "copy_object"
    with pytest.raises(StorageError):
        s3.stage_project_workspace("proj-a")
    fake.fail_on_operation = None
    assert svc.read_file("proj-a", "01_raw/data.jsonl") == b'{"a":1}\n'


# ---------------------------------------------------------------------------
# Workstream C & D: Observability, Health/Readiness, Metrics, & Rate Limiting
# ---------------------------------------------------------------------------


def _build_test_app(
    tmp_path: Path, settings: Settings, rate_limiter: Any | None = None
) -> tuple[Any, Any]:
    from collections.abc import Generator

    from sqlalchemy.orm import Session, sessionmaker

    from app.core.config import get_settings
    from app.database.base import Base
    from app.database.session import get_db

    settings.resolved_projects_dir.mkdir(parents=True, exist_ok=True)
    engine = create_db_engine(f"sqlite:///{tmp_path / 'api_test.db'}")
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)

    def _override_db() -> Generator[Session, None, None]:
        db = sf()
        try:
            yield db
        finally:
            db.close()

    worker = WorkflowWorker(settings=settings, session_factory=sf, enable_polling=False)
    app = create_app(worker=worker, rate_limiter=rate_limiter, settings_override=settings)
    app.dependency_overrides[get_db] = _override_db
    app.dependency_overrides[get_settings] = lambda: settings
    return app, engine


def test_request_id_sanitization_logging_health_and_metrics(tmp_path: Path) -> None:
    """Request correlation sanitizes headers, health separates liveness/readiness, metrics work."""
    assert sanitize_request_id("valid-req_123.abc") == "valid-req_123.abc"
    injected = sanitize_request_id('bad\n{"injected":true}')
    assert "\n" not in injected and len(injected) == 32

    token = request_id_var.set("corr-42")
    try:
        formatter = JsonFormatter()
        rec = logging.LogRecord("adb.test", logging.INFO, __file__, 1, "hello", (), None)
        parsed = json.loads(formatter.format(rec))
        assert parsed["request_id"] == "corr-42"
        assert parsed["message"] == "hello"
    finally:
        request_id_var.reset(token)

    settings = Settings(adb_workspace_root=tmp_path, rate_limit_enabled=False)
    app, engine = _build_test_app(tmp_path, settings)
    try:
        with TestClient(app) as client:
            r_live = client.get("/health", headers={"X-Request-ID": "trace-abc"})
            assert r_live.status_code == 200
            assert r_live.headers["X-Request-ID"] == "trace-abc"

            r_ready = client.get("/ready")
            assert r_ready.status_code == 200
            assert r_ready.json()["status"] == "ready"

            r_metrics = client.get("/metrics")
            assert r_metrics.status_code == 200
            assert "adb_http_requests_total" in r_metrics.text
    finally:
        engine.dispose()


def test_rate_limiting_memory_redis_and_exclusions(tmp_path: Path) -> None:
    """Rate limiter enforces 429 + Retry-After, excludes health/metrics, fails closed on Redis."""
    mem = InMemoryRateLimiter()
    d1 = mem.check_and_consume("k1", limit=2, window_seconds=60)
    d2 = mem.check_and_consume("k1", limit=2, window_seconds=60)
    d3 = mem.check_and_consume("k1", limit=2, window_seconds=60)
    assert d1.allowed and d1.remaining == 1
    assert d2.allowed and d2.remaining == 0
    assert not d3.allowed and d3.retry_after_seconds >= 1
    # Independent client key is still allowed
    assert mem.check_and_consume("k2", limit=2, window_seconds=60).allowed

    # Redis shared limiter + failure behavior
    fake_redis = FakeRedisClient()
    rlim = RedisRateLimiter(redis_url="redis://localhost:6379/0", client=fake_redis)
    assert rlim.check_and_consume("rk", limit=1, window_seconds=60).allowed
    assert not rlim.check_and_consume("rk", limit=1, window_seconds=60).allowed
    fake_redis.fail = True
    with pytest.raises(RateLimitBackendError):
        rlim.check_and_consume("rk", limit=1, window_seconds=60)

    # App middleware integration: health excluded, LLM limited at 429, Redis failure -> 503
    settings = Settings(
        adb_workspace_root=tmp_path,
        rate_limit_enabled=True,
        rate_limit_backend="memory",
        rate_limit_llm_requests=2,
        rate_limit_default_requests=10,
    )
    app, engine = _build_test_app(tmp_path, settings, rate_limiter=mem)
    try:
        with TestClient(app) as client:
            authenticate_client_as_admin(client, sessionmaker(bind=engine))
            for _ in range(5):
                assert client.get("/health").status_code == 200
                assert client.get("/metrics").status_code == 200

            # 2 LLM requests allowed, 3rd returns 429 with Retry-After
            assert client.get("/api/v1/llm/models").status_code == 200
            assert client.get("/api/v1/llm/models").status_code == 200
            blocked = client.get("/api/v1/llm/models")
            assert blocked.status_code == 429
            assert blocked.json()["error_code"] == "rate_limit_exceeded"
            assert int(blocked.headers["Retry-After"]) >= 1

            # Redis failure returns 503 fail-closed
            app.state.rate_limiter = rlim
            r503 = client.get("/api/v1/llm/models")
            assert r503.status_code == 503
            assert r503.json()["error_code"] == "rate_limit_backend_unavailable"
    finally:
        engine.dispose()

    assert isinstance(build_rate_limiter(Settings(rate_limit_enabled=True)), InMemoryRateLimiter)
    assert build_rate_limiter(Settings(rate_limit_enabled=False)) is None
    _ = uuid.uuid4()


def test_trusted_proxy_ip_extraction_and_spoofing_protection() -> None:
    """Trusted-proxy chain parsing walks right-to-left and blocks XFF spoofing."""
    from app.core.rate_limit import derive_client_key_hash, resolve_client_ip

    # 1. Direct client without a proxy
    assert (
        resolve_client_ip(
            client_host="198.51.100.10",
            forwarded_for=None,
            trusted_proxy_hosts="10.0.0.1",
        )
        == "198.51.100.10"
    )

    # 2. Trusted proxy with normal forwarded chain
    assert (
        resolve_client_ip(
            client_host="10.0.0.1",
            forwarded_for="198.51.100.10",
            trusted_proxy_hosts="10.0.0.0/8",
        )
        == "198.51.100.10"
    )

    # 3 & 9. Attacker-supplied spoofed leftmost address cannot change resolved identity
    real_hash = derive_client_key_hash(
        client_host="10.0.0.1",
        forwarded_for="198.51.100.10",
        trusted_proxy_hosts="10.0.0.1",
    )
    spoof_hash = derive_client_key_hash(
        client_host="10.0.0.1",
        forwarded_for="1.2.3.4, 5.6.7.8, 198.51.100.10",
        trusted_proxy_hosts="10.0.0.1",
    )
    assert real_hash == spoof_hash

    # 4. Multiple trusted proxies skipped from right to left
    assert (
        resolve_client_ip(
            client_host="10.0.0.1",
            forwarded_for="1.2.3.4, 198.51.100.22, 10.0.0.2, 10.0.0.3",
            trusted_proxy_hosts="10.0.0.1,10.0.0.2,10.0.0.3",
        )
        == "198.51.100.22"
    )

    # 5. Untrusted immediate peer supplying X-Forwarded-For is ignored
    assert (
        resolve_client_ip(
            client_host="203.0.113.5",
            forwarded_for="198.51.100.10",
            trusted_proxy_hosts="10.0.0.1",
        )
        == "203.0.113.5"
    )

    # 6. Invalid IPv4 / IPv6 entries fall back to immediate peer; valid IPv6 works
    assert (
        resolve_client_ip(
            client_host="10.0.0.1",
            forwarded_for="999.999.999.999",
            trusted_proxy_hosts="10.0.0.1",
        )
        == "10.0.0.1"
    )
    assert (
        resolve_client_ip(
            client_host="10.0.0.1",
            forwarded_for="2001:db8::zzzz",
            trusted_proxy_hosts="10.0.0.1",
        )
        == "10.0.0.1"
    )
    assert (
        resolve_client_ip(
            client_host="10.0.0.1",
            forwarded_for="2001:0db8:0000:0000:0000:0000:0000:0001",
            trusted_proxy_hosts="10.0.0.1",
        )
        == "2001:db8::1"
    )

    # 7. Empty and malformed forwarded headers fall back to immediate peer
    for bad_xff in ("", "   ", ",", "spoofed\ninjection"):
        assert (
            resolve_client_ip(
                client_host="10.0.0.1",
                forwarded_for=bad_xff,
                trusted_proxy_hosts="10.0.0.1",
            )
            == "10.0.0.1"
        )

    # 8. Different actual client IPs produce different rate-limit keys
    h1 = derive_client_key_hash(
        client_host="10.0.0.1", forwarded_for="198.51.100.10", trusted_proxy_hosts="10.0.0.1"
    )
    h2 = derive_client_key_hash(
        client_host="10.0.0.1", forwarded_for="198.51.100.11", trusted_proxy_hosts="10.0.0.1"
    )
    assert h1 != h2


def test_s3_staging_self_compensation_and_rollback_invariants(tmp_path: Path) -> None:
    """Failed S3 staging never leaves an active project missing original objects."""
    fake = FakeS3Client(bucket="adb-test")
    s3 = S3Storage(bucket="adb-test", prefix="adb", client=fake)
    svc = StorageService(s3)
    svc.create_project_workspace("comp-proj")
    svc.save_file("comp-proj", "01_raw/a.txt", b"alpha-content", overwrite=True)
    svc.save_file("comp-proj", "01_raw/b.txt", b"beta-content", overwrite=True)

    # 2. Copy failure before all objects copied -> partial archive removed, originals intact
    fake.fail_on_copy_at_call = 2
    with pytest.raises(StorageError):
        s3.stage_project_workspace("comp-proj")
    fake.fail_on_copy_at_call = None
    assert svc.read_file("comp-proj", "01_raw/a.txt") == b"alpha-content"
    assert svc.read_file("comp-proj", "01_raw/b.txt") == b"beta-content"
    assert not [k for k in fake._objects if "_archived/" in k]

    # 3. Failure deleting the FIRST original object -> originals intact, archive cleaned
    fake.delete_call_count = 0
    fake.fail_on_delete_at_call = 1
    with pytest.raises(StorageError, match="safely restored"):
        s3.stage_project_workspace("comp-proj")
    fake.fail_on_delete_at_call = None
    assert svc.read_file("comp-proj", "01_raw/a.txt") == b"alpha-content"
    assert svc.read_file("comp-proj", "01_raw/b.txt") == b"beta-content"
    assert not [k for k in fake._objects if "_archived/" in k]

    # 4 & 5. Failure deleting a LATER original object after >=1 deletion -> compensated & verified!
    fake.delete_call_count = 0
    fake.fail_on_delete_at_call = 2
    with pytest.raises(StorageError, match="safely restored"):
        s3.stage_project_workspace("comp-proj")
    fake.fail_on_delete_at_call = None
    assert svc.read_file("comp-proj", "01_raw/a.txt") == b"alpha-content"
    assert svc.read_file("comp-proj", "01_raw/b.txt") == b"beta-content"
    assert not [k for k in fake._objects if "_archived/" in k]

    # 6. Compensation failure -> archived objects remain available under _archived/
    fake.delete_call_count = 0
    fake.fail_on_delete_at_call = 2
    fake.fail_on_restore_copy = True
    with pytest.raises(StorageError, match="archived objects are preserved"):
        s3.stage_project_workspace("comp-proj")
    fake.fail_on_delete_at_call = None
    fake.fail_on_restore_copy = False
    archived_keys = [k for k in fake._objects if "_archived/comp-proj__" in k]
    assert len(archived_keys) >= 2
    # Clean up test archive and restore b.txt for archival/deletion tests
    for k in archived_keys:
        fake._objects.pop(k, None)
    svc.save_file("comp-proj", "01_raw/b.txt", b"beta-content", overwrite=True)

    # 1 & 8. Successful archival (archive=True) and permanent deletion (confirm=True)
    arch_prefix = s3.delete_project_workspace("comp-proj", archive=True)
    assert arch_prefix is not None and "_archived/comp-proj__" in arch_prefix
    assert len(svc.list_files("comp-proj")) == 0
    assert any(k.startswith(arch_prefix) for k in fake._objects)

    s3.restore_staged_workspace("comp-proj", arch_prefix)
    assert svc.read_file("comp-proj", "01_raw/a.txt") == b"alpha-content"
    assert s3.delete_project_workspace("comp-proj", confirm=True) is None
    assert not [k for k in fake._objects if "comp-proj" in k]
    _ = tmp_path


def test_metrics_dependency_honesty_and_frontend_nginx_routing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Metrics endpoint fails honestly when prometheus-client missing; Nginx avoids /api/api."""
    from app.api import health as health_mod

    # 1. Dependency present & enabled -> 200 OK
    s_on = Settings(adb_workspace_root=tmp_path, metrics_enabled=True, rate_limit_enabled=False)
    app_on, eng_on = _build_test_app(tmp_path, s_on)
    try:
        with TestClient(app_on) as client:
            assert client.get("/metrics").status_code == 200
            # Dependency absent while enabled -> 501 Not Implemented (never 200 placeholder)
            monkeypatch.setattr(health_mod, "is_metrics_available", lambda: False)
            r501 = client.get("/metrics")
            assert r501.status_code == 501
            assert "prometheus-client" in r501.json()["detail"]
    finally:
        eng_on.dispose()

    # 2. METRICS_ENABLED=false -> 404 Not Found
    monkeypatch.setattr(health_mod, "is_metrics_available", lambda: True)
    s_off = Settings(adb_workspace_root=tmp_path, metrics_enabled=False, rate_limit_enabled=False)
    monkeypatch.setattr(health_mod, "get_settings", lambda: s_off)
    app_off, eng_off = _build_test_app(tmp_path, s_off)
    try:
        with TestClient(app_off) as client:
            assert client.get("/metrics").status_code == 404
    finally:
        eng_off.dispose()

    # 3. Frontend Dockerfile, Nginx, and Compose routing checks
    repo_root = Path(__file__).resolve().parents[2]
    fe_dockerfile = (repo_root / "frontend" / "Dockerfile").read_text(encoding="utf-8")
    nginx_conf = (repo_root / "frontend" / "nginx.conf").read_text(encoding="utf-8")
    compose_yml = (repo_root / "docker-compose.yml").read_text(encoding="utf-8")

    assert 'ARG VITE_API_BASE_URL=""' in fe_dockerfile
    assert "VITE_API_BASE_URL=/api\n" not in fe_dockerfile
    assert "proxy_pass http://backend:8000;" in nginx_conf
    assert "proxy_pass http://backend:8000/api/;" not in nginx_conf
    assert "VITE_API_BASE_URL: ${VITE_API_BASE_URL:-}" in compose_yml
    assert "AWS_ACCESS_KEY_ID:" in compose_yml
    assert "minio-init:" in compose_yml
