"""Filesystem storage and security tests."""

import hashlib
from pathlib import Path

import pytest

from app.storage import (
    PROJECT_WORKSPACE_DIRS,
    FileAlreadyExistsError,
    FileNotFoundStorageError,
    InvalidSlugError,
    LocalStorage,
    PathTraversalError,
    StoragePermissionError,
    WorkspaceDeletionNotConfirmedError,
    sanitize_slug,
)


def test_workspace_creation_and_file_lifecycle(tmp_path: Path) -> None:
    """Workspace creates all subdirectories and supports atomic write/read/checksum/list."""
    storage = LocalStorage(tmp_path)
    info = storage.create_project_workspace("demo-project")
    assert Path(info.workspace_path).is_dir()
    for subdir in PROJECT_WORKSPACE_DIRS:
        assert (Path(info.workspace_path) / subdir).is_dir()

    payload = b'{"prompt": "hello"}\n'
    meta = storage.save_file("demo-project", "00_requirements/spec.jsonl", payload)
    assert meta.size_bytes == len(payload)
    assert meta.sha256 == hashlib.sha256(payload).hexdigest()
    assert storage.file_exists("demo-project", "00_requirements/spec.jsonl")
    assert storage.read_file("demo-project", "00_requirements/spec.jsonl") == payload
    assert storage.calculate_checksum("demo-project", "00_requirements/spec.jsonl") == meta.sha256

    listed = storage.list_files("demo-project")
    assert len(listed) == 1
    assert listed[0].relative_path == "00_requirements/spec.jsonl"

    usage = storage.get_project_storage_usage("demo-project")
    assert usage.exists is True
    assert usage.file_count == 1
    assert usage.total_bytes == len(payload)

    storage.delete_file("demo-project", "00_requirements/spec.jsonl")
    assert not storage.file_exists("demo-project", "00_requirements/spec.jsonl")


def test_duplicate_write_and_missing_file_errors(tmp_path: Path) -> None:
    """Duplicate writes fail by default and missing files raise FileNotFoundStorageError."""
    storage = LocalStorage(tmp_path)
    storage.create_project_workspace("dup-test")
    storage.save_file("dup-test", "01_research/notes.txt", "v1")

    with pytest.raises(FileAlreadyExistsError):
        storage.save_file("dup-test", "01_research/notes.txt", "v2")

    storage.save_file("dup-test", "01_research/notes.txt", "v2", overwrite=True)
    assert storage.read_file("dup-test", "01_research/notes.txt") == b"v2"

    with pytest.raises(FileNotFoundStorageError):
        storage.read_file("dup-test", "01_research/missing.txt")


def test_path_traversal_and_invalid_slug_blocked(tmp_path: Path) -> None:
    """Path traversal, absolute paths, and unsafe slugs are rejected."""
    storage = LocalStorage(tmp_path)
    storage.create_project_workspace("safe-proj")

    with pytest.raises(PathTraversalError):
        storage.save_file("safe-proj", "../escape.txt", "bad")

    with pytest.raises(PathTraversalError):
        storage.read_file("safe-proj", "/etc/passwd")

    with pytest.raises(InvalidSlugError):
        storage.create_project_workspace("../bad-slug")

    with pytest.raises(InvalidSlugError):
        sanitize_slug("!!!")


def test_workspace_deletion_requires_confirmation_or_archive(tmp_path: Path) -> None:
    """Workspace deletion refuses to run silently without confirm or archive."""
    storage = LocalStorage(tmp_path)
    storage.create_project_workspace("archive-me")

    with pytest.raises(WorkspaceDeletionNotConfirmedError):
        storage.delete_project_workspace("archive-me")

    archived_path = storage.delete_project_workspace("archive-me", archive=True)
    assert archived_path is not None
    assert Path(archived_path).is_dir()
    assert not (tmp_path / "archive-me").exists()


def test_permission_error_handling(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """OS PermissionError is translated into StoragePermissionError."""
    storage = LocalStorage(tmp_path)
    storage.create_project_workspace("perm-proj")

    def _deny(*_args: object, **_kwargs: object) -> bytes:
        raise PermissionError("denied")

    monkeypatch.setattr(Path, "read_bytes", _deny)
    target = tmp_path / "perm-proj" / "00_requirements" / "a.txt"
    target.write_text("hello", encoding="utf-8")

    with pytest.raises(StoragePermissionError):
        storage.read_file("perm-proj", "00_requirements/a.txt")
