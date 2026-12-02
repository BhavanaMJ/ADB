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


def _inspect_lock_file(
    lock_path: Path, *, stale_after_seconds: float
) -> tuple[bool, str | None, str]:
    """Inspect an existing lock file and return `(is_stale, owner_token, status_detail)`.

    Conservative recovery assumptions:
    - A valid lock payload with `expires_at > now` is treated as live and never reclaimed.
    - A valid lock payload with `expires_at <= now` is treated as stale (crashed owner).
    - An unparseable/corrupt lock file is only treated as stale once its filesystem mtime
      exceeds `stale_after_seconds`; before then it is treated as potentially mid-write
      (fail-closed).
    - If reading or stat-ing fails (e.g. permission error), fail closed by raising
      `ExportEngineError`.
    """
    now = datetime.now(timezone.utc)
    try:
        raw = lock_path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return False, None, "missing"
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
            return False, owner, f"active owner={owner!r} until {expires_at.isoformat()}"
        return True, owner, f"expired owner={owner!r} at {expires_at.isoformat()}"
    except Exception:
        # Corrupt/legacy/empty lock file: fall back to conservative mtime check.
        try:
            st = lock_path.stat()
        except FileNotFoundError:
            return False, None, "missing"
        except OSError as exc:
            raise ExportEngineError(
                f"Cannot stat corrupt atomic lock {lock_path.name!r}: {exc}."
            ) from exc
        age = time.time() - st.st_mtime
        if age >= stale_after_seconds:
            return True, None, f"corrupt lock aged {age:.2f}s >= {stale_after_seconds:.2f}s"
        return False, None, f"unparseable lock aged {age:.2f}s < {stale_after_seconds:.2f}s"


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
        now = datetime.now(timezone.utc)
        payload = {
            "owner": owner_token,
            "pid": os.getpid(),
            "created_at": now.isoformat(),
            "expires_at": (now + timedelta(seconds=stale_after_seconds)).isoformat(),
        }
        payload_bytes = json.dumps(payload).encode("utf-8")
        tmp_path = _write_temp_lock_file(lock_path.parent, payload_bytes)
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
            # Attempt atomic ownership transition guarded by a short-lived .recovering lock.
            rec_token = str(uuid.uuid4())
            rec_now = datetime.now(timezone.utc)
            rec_payload = json.dumps(
                {
                    "owner": rec_token,
                    "pid": os.getpid(),
                    "created_at": rec_now.isoformat(),
                    "expires_at": (
                        rec_now + timedelta(seconds=stale_after_seconds)
                    ).isoformat(),
                }
            ).encode("utf-8")
            rec_tmp = _write_temp_lock_file(lock_path.parent, rec_payload)
            acquired_recovery = False
            try:
                try:
                    os.link(rec_tmp, recovery_lock_path)
                    acquired_recovery = True
                except FileExistsError:
                    # Check if the recovery lock itself is stale from a crashed recoverer.
                    rec_stale, _, _ = _inspect_lock_file(
                        recovery_lock_path, stale_after_seconds=stale_after_seconds
                    )
                    if rec_stale:
                        try:
                            os.replace(rec_tmp, recovery_lock_path)
                            acquired_recovery = True
                        except OSError:
                            acquired_recovery = False
                    else:
                        acquired_recovery = False
            finally:
                rec_tmp.unlink(missing_ok=True)

            if acquired_recovery:
                try:
                    still_stale, current_owner, last_status = _inspect_lock_file(
                        lock_path, stale_after_seconds=stale_after_seconds
                    )
                    if still_stale and current_owner == stale_owner:
                        swap_now = datetime.now(timezone.utc)
                        swap_payload = json.dumps(
                            {
                                "owner": owner_token,
                                "pid": os.getpid(),
                                "created_at": swap_now.isoformat(),
                                "expires_at": (
                                    swap_now + timedelta(seconds=stale_after_seconds)
                                ).isoformat(),
                            }
                        ).encode("utf-8")
                        swap_tmp = _write_temp_lock_file(lock_path.parent, swap_payload)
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
