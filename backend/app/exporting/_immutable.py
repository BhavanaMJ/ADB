"""Shared immutable create-only / idempotent file write helpers for exports."""

import hashlib
from datetime import datetime, timezone

from app.exporting.exceptions import ExportConflictError
from app.storage import FileMetadata, StorageService
from app.storage.exceptions import FileNotFoundStorageError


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
        meta = storage.save_file(project_slug, relative_path, data, overwrite=False)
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
