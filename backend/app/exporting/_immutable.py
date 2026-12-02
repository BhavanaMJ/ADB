"""Shared immutable create-only / idempotent file write and reservation helpers."""

import hashlib
import os
from datetime import datetime, timezone

from app.exporting.exceptions import ExportConflictError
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


def try_create_exclusive(
    *,
    storage: StorageService,
    project_slug: str,
    relative_path: str,
    data: bytes,
) -> bool:
    """Atomically create relative_path only if it does not exist; return False if present."""
    backend = getattr(storage, "_backend", None)
    if isinstance(backend, LocalStorage):
        target = backend.path_manager.resolve_safe_path(project_slug, relative_path)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(str(target), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
        except FileExistsError:
            return False
        try:
            os.write(fd, data)
        finally:
            os.close(fd)
        return True

    try:
        storage.save_file(project_slug, relative_path, data, overwrite=False)
        return True
    except FileAlreadyExistsError:
        return False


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
