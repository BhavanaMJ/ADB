"""Shared immutable create-only / idempotent file write and atomic reservation helpers."""

import hashlib
import json
import os
import tempfile
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.exporting.exceptions import ExportConflictError, ExportEngineError
from app.storage import FileMetadata, LocalStorage, StorageService
from app.storage.exceptions import FileAlreadyExistsError, FileNotFoundStorageError

# Conservative default lock lease expiry for short-lived atomic state transitions.
# Normal lock holders perform a few metadata/rename operations in milliseconds;
# a lock older than this threshold is assumed to belong to a crashed process.
DEFAULT_LOCK_STALE_AFTER_SECONDS = 30.0


def save_immutable_bytes(
    *,
    storage: StorageService,
    project_slug: str,
    relative_path: str,
    data: bytes,
    created_paths: list[str] | None = None,
) -> tuple[FileMetadata, bool]:
    """Write bytes immutably: idempotent if identical, conflict if different, else create-only."""
    expected_sha = hashlib.sha256(data).hexdigest()
    try:
        existing = storage.read_file(project_slug, relative_path)
    except FileNotFoundStorageError:
        try:
            meta = storage.save_file(project_slug, relative_path, data, overwrite=False)
        except FileAlreadyExistsError:
            existing = storage.read_file(project_slug, relative_path)
        else:
            if created_paths is not None:
                created_paths.append(relative_path)
            return meta, True

    existing_sha = hashlib.sha256(existing).hexdigest()
    if existing_sha != expected_sha:
        raise ExportConflictError(
            f"Immutable export conflict at {relative_path!r}: "
            f"existing sha256={existing_sha} differs from new sha256={expected_sha}"
        )

    return (
        FileMetadata(
            relative_path=relative_path,
            size_bytes=len(existing),
            sha256=existing_sha,
            modified_at=datetime.now(timezone.utc),
        ),
        False,
    )


def write_bytes_atomic(
    *,
    storage: StorageService,
    project_slug: str,
    relative_path: str,
    data: bytes,
) -> None:
    """Atomically write or replace a file inside LocalStorage via temp file + os.replace."""
    backend = getattr(storage, "_backend", None)
    if not isinstance(backend, LocalStorage):
        raise ExportEngineError(
            "Atomic reservation operations require LocalStorage filesystem primitives."
        )
    target = backend.path_manager.resolve_safe_path(project_slug, relative_path)
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".atomic_", suffix=".tmp", dir=str(target.parent))
    tmp_path = Path(tmp_name)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    try:
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _write_temp_lock_file(directory: Path, payload_bytes: bytes) -> Path:
    """Create a synced temporary lock file in `directory` ready for os.link/os.replace."""
    fd, tmp_name = tempfile.mkstemp(prefix=".lock_tmp_", suffix=".tmp", dir=str(directory))
    tmp_path = Path(tmp_name)
    try:
        os.write(fd, payload_bytes)
        os.fsync(fd)
    except Exception:
        os.close(fd)
        tmp_path.unlink(missing_ok=True)
        raise
    os.close(fd)
    return tmp_path


def _inspect_lock_with_identity(
    lock_path: Path, *, stale_after_seconds: float
) -> tuple[bool, str | None, str | None, str]:
    """Inspect an existing lock file and return `(is_stale, owner, identity_key, status_detail)`.

    Conservative recovery assumptions:
    - A valid lock payload with `expires_at > now` is treated as live and never reclaimed.
    - A valid lock payload with `expires_at <= now` is treated as stale (crashed owner)
      with `identity_key = f"owner:{owner}"`.
    - An unparseable/corrupt lock file is only treated as stale once its filesystem mtime
      exceeds `stale_after_seconds`, using `corrupt:{st_dev}:{st_ino}:{st_mtime_ns}`.
    - If reading or stat-ing fails (e.g. permission error), fail closed by raising
      `ExportEngineError`.
    """
    now = datetime.now(timezone.utc)
    try:
        raw = lock_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False, None, None, "missing"
    except OSError as exc:
        raise ExportEngineError(
            f"Cannot inspect atomic lock {lock_path.name!r}: {exc}. "
            "Verify filesystem permissions before retrying export."
        ) from exc

    try:
        data: dict[str, Any] = json.loads(raw)
        if not isinstance(data, dict):
            raise ValueError("lock payload is not a JSON object")
        owner = data.get("owner")
        expires_raw = data.get("expires_at")
        if not isinstance(owner, str) or not owner or not isinstance(expires_raw, str):
            raise ValueError("missing owner or expires_at")
        expires_at = datetime.fromisoformat(expires_raw)
        if expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=timezone.utc)
        if expires_at > now:
            return (
                False,
                owner,
                f"owner:{owner}",
                f"active owner={owner!r} until {expires_at.isoformat()}",
            )
        return True, owner, f"owner:{owner}", f"expired owner={owner!r} at {expires_at.isoformat()}"
    except Exception:
        # Corrupt/legacy/empty lock file: fall back to conservative mtime check.
        try:
            st = lock_path.stat()
        except FileNotFoundError:
            return False, None, None, "missing"
        except OSError as exc:
            raise ExportEngineError(
                f"Cannot stat corrupt atomic lock {lock_path.name!r}: {exc}."
            ) from exc
        age = time.time() - st.st_mtime
        identity = f"corrupt:{st.st_dev}:{st.st_ino}:{st.st_mtime_ns}"
        if age >= stale_after_seconds:
            return (
                True,
                None,
                identity,
                f"corrupt lock aged {age:.2f}s >= {stale_after_seconds:.2f}s",
            )
        return (
            False,
            None,
            identity,
            f"unparseable lock aged {age:.2f}s < {stale_after_seconds:.2f}s",
        )


def _inspect_lock_file(
    lock_path: Path, *, stale_after_seconds: float
) -> tuple[bool, str | None, str]:
    """Compatibility wrapper returning `(is_stale, owner_token, status_detail)`."""
    is_stale, owner, _, status = _inspect_lock_with_identity(
        lock_path, stale_after_seconds=stale_after_seconds
    )
    return is_stale, owner, status


def _unlink_if_owner(lock_path: Path, owner_token: str) -> None:
    """Remove `lock_path` only if its JSON `owner` matches `owner_token`."""
    try:
        raw = lock_path.read_text(encoding="utf-8")
        data = json.loads(raw)
        if isinstance(data, dict) and data.get("owner") == owner_token:
            lock_path.unlink(missing_ok=True)
    except FileNotFoundError:
        pass
    except Exception:
        # Fail closed: never delete a lock whose ownership cannot be confirmed.
        pass


def _build_lock_payload_bytes(owner_token: str, stale_after_seconds: float) -> bytes:
    """Serialize an owner-tokenized lock payload with conservative expiry."""
    now = datetime.now(timezone.utc)
    payload = {
        "owner": owner_token,
        "pid": os.getpid(),
        "created_at": now.isoformat(),
        "expires_at": (now + timedelta(seconds=stale_after_seconds)).isoformat(),
    }
    return json.dumps(payload).encode("utf-8")


def _acquire_recovery_lock(
    *,
    recovery_lock_path: Path,
    stale_after_seconds: float,
) -> tuple[str | None, str]:
    """Atomically acquire `.recovering` lock, using an exclusive per-owner takeover guard.

    Returns `(rec_token, status_detail)`. When `rec_token` is None, recovery ownership was
    not obtained (live recovery lock in progress or contended takeover) and the caller must
    retry or fail closed.
    """
    rec_token = str(uuid.uuid4())
    rec_tmp = _write_temp_lock_file(
        recovery_lock_path.parent,
        _build_lock_payload_bytes(rec_token, stale_after_seconds),
    )
    try:
        os.link(rec_tmp, recovery_lock_path)
        rec_tmp.unlink(missing_ok=True)
        return rec_token, "acquired"
    except FileExistsError:
        pass
    except Exception:
        rec_tmp.unlink(missing_ok=True)
        raise

    rec_stale, _, rec_identity, rec_status = _inspect_lock_with_identity(
        recovery_lock_path, stale_after_seconds=stale_after_seconds
    )
    if not rec_stale or rec_identity is None:
        rec_tmp.unlink(missing_ok=True)
        return None, f"recovery lock {rec_status}"

    # Exclusive transition guard keyed by the specific stale identity being replaced.
    guard_key = hashlib.sha256(rec_identity.encode("utf-8")).hexdigest()[:16]
    guard_path = recovery_lock_path.with_name(f"{recovery_lock_path.name}.takeover.{guard_key}")
    guard_token = str(uuid.uuid4())
    guard_tmp = _write_temp_lock_file(
        recovery_lock_path.parent,
        _build_lock_payload_bytes(guard_token, stale_after_seconds),
    )
    try:
        try:
            os.link(guard_tmp, guard_path)
        except FileExistsError:
            rec_tmp.unlink(missing_ok=True)
            return None, f"recovery takeover already in progress for {rec_identity}"
    finally:
        guard_tmp.unlink(missing_ok=True)

    try:
        still_stale, _, current_identity, current_status = _inspect_lock_with_identity(
            recovery_lock_path, stale_after_seconds=stale_after_seconds
        )
        if not still_stale or current_identity != rec_identity:
            rec_tmp.unlink(missing_ok=True)
            return None, f"recovery lock changed during takeover ({current_status})"
        try:
            os.replace(rec_tmp, recovery_lock_path)
        except Exception:
            rec_tmp.unlink(missing_ok=True)
            raise
        return rec_token, "recovered"
    finally:
        _unlink_if_owner(guard_path, guard_token)


@contextmanager
def atomic_version_lock(
    *,
    storage: StorageService,
    project_slug: str,
    lock_rel_path: str,
    timeout_seconds: float = 5.0,
    stale_after_seconds: float = DEFAULT_LOCK_STALE_AFTER_SECONDS,
) -> Iterator[None]:
    """Acquire a crash-recoverable, owner-verified exclusive lock file for atomic transitions."""
    backend = getattr(storage, "_backend", None)
    if not isinstance(backend, LocalStorage):
        raise ExportEngineError(
            "Concurrency-safe export reservation requires LocalStorage atomic primitives."
        )
    lock_path = backend.path_manager.resolve_safe_path(project_slug, lock_rel_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    recovery_lock_path = lock_path.with_name(f"{lock_path.name}.recovering")

    owner_token = str(uuid.uuid4())
    deadline = time.monotonic() + timeout_seconds
    last_status = "contended"

    while True:
        tmp_path = _write_temp_lock_file(
            lock_path.parent, _build_lock_payload_bytes(owner_token, stale_after_seconds)
        )
        try:
            os.link(tmp_path, lock_path)
            tmp_path.unlink(missing_ok=True)
            break
        except FileExistsError:
            tmp_path.unlink(missing_ok=True)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise

        is_stale, stale_owner, last_status = _inspect_lock_file(
            lock_path, stale_after_seconds=stale_after_seconds
        )
        if is_stale:
            rec_token, rec_status = _acquire_recovery_lock(
                recovery_lock_path=recovery_lock_path,
                stale_after_seconds=stale_after_seconds,
            )
            if rec_token is None:
                last_status = rec_status
            else:
                try:
                    still_stale, current_owner, last_status = _inspect_lock_file(
                        lock_path, stale_after_seconds=stale_after_seconds
                    )
                    if still_stale and current_owner == stale_owner:
                        swap_tmp = _write_temp_lock_file(
                            lock_path.parent,
                            _build_lock_payload_bytes(owner_token, stale_after_seconds),
                        )
                        try:
                            os.replace(swap_tmp, lock_path)
                        except Exception:
                            swap_tmp.unlink(missing_ok=True)
                            raise
                        break
                finally:
                    _unlink_if_owner(recovery_lock_path, rec_token)

        if time.monotonic() >= deadline:
            raise ExportEngineError(
                f"Timed out waiting for atomic reservation lock {lock_rel_path!r} "
                f"({last_status}). If no export process is active, remove the stale lock "
                "or wait for its lease expiry before retrying."
            )
        time.sleep(0.005)

    try:
        yield
    finally:
        _unlink_if_owner(lock_path, owner_token)


def remove_workspace_file(
    *,
    storage: StorageService,
    project_slug: str,
    relative_path: str,
) -> None:
    """Safely remove a file inside a project workspace if it exists."""
    backend = getattr(storage, "_backend", None)
    if isinstance(backend, LocalStorage):
        try:
            target = backend.path_manager.resolve_safe_path(project_slug, relative_path)
            if target.is_file():
                target.unlink(missing_ok=True)
        except Exception:
            pass
