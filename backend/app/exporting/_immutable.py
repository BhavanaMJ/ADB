"""Shared immutable create-only / idempotent file write and atomic reservation helpers."""

import hashlib
import os
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from app.exporting.exceptions import ExportConflictError, ExportEngineError
from app.storage import FileMetadata, LocalStorage, StorageService
from app.storage.exceptions import FileAlreadyExistsError, FileNotFoundStorageError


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


@contextmanager
def atomic_version_lock(
    *,
    storage: StorageService,
    project_slug: str,
    lock_rel_path: str,
    timeout_seconds: float = 5.0,
) -> Iterator[None]:
    """Acquire a short-lived exclusive O_CREAT|O_EXCL lock file for atomic state transitions."""
    backend = getattr(storage, "_backend", None)
    if not isinstance(backend, LocalStorage):
        raise ExportEngineError(
            "Concurrency-safe export reservation requires LocalStorage atomic primitives."
        )
    lock_path = backend.path_manager.resolve_safe_path(project_slug, lock_rel_path)
    lock_path.parent.mkdir(parents=True, exist_ok=True)

    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            fd = os.open(str(lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            os.close(fd)
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise ExportEngineError(
                    f"Timed out waiting for atomic reservation lock {lock_rel_path!r}"
                ) from None
            time.sleep(0.005)
    try:
        yield
    finally:
        lock_path.unlink(missing_ok=True)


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
