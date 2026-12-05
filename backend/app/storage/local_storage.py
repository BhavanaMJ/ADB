"""Local filesystem implementation of StorageBackend."""

import hashlib
import os
import shutil
import tempfile
from datetime import datetime, timezone
from pathlib import Path

from app.storage.base import FileMetadata, StorageBackend, StorageUsage, WorkspaceInfo
from app.storage.exceptions import (
    FileAlreadyExistsError,
    FileNotFoundStorageError,
    StoragePermissionError,
    WorkspaceDeletionNotConfirmedError,
)
from app.storage.path_manager import PathManager

PROJECT_WORKSPACE_DIRS: tuple[str, ...] = (
    "00_requirements",
    "01_research",
    "02_architecture",
    "03_generation",
    "03_generation/batches",
    "03_generation/rejected",
    "04_quality",
    "05_benchmark",
    "06_audit",
    "07_packaging",
    "08_chatgpt_review",
    "09_releases",
    "logs",
    "manifests",
)


def _sha256_file(path: Path) -> str:
    """Compute SHA-256 hex digest of a file in streaming chunks."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


class LocalStorage(StorageBackend):
    """Local filesystem storage backend rooted at the configured projects directory."""

    def __init__(self, base_projects_dir: Path) -> None:
        self._paths = PathManager(base_projects_dir)

    @property
    def path_manager(self) -> PathManager:
        """Return underlying PathManager instance."""
        return self._paths

    def create_project_workspace(self, project_slug: str) -> WorkspaceInfo:
        """Create the standard project workspace directory hierarchy."""
        project_root = self._paths.get_project_root(project_slug)
        try:
            project_root.mkdir(parents=True, exist_ok=True)
            for subdir in PROJECT_WORKSPACE_DIRS:
                (project_root / subdir).mkdir(parents=True, exist_ok=True)
        except PermissionError as exc:
            raise StoragePermissionError(
                f"Permission denied creating workspace for {project_slug!r}"
            ) from exc

        return WorkspaceInfo(
            project_slug=project_slug,
            workspace_path=str(project_root),
            directories=list(PROJECT_WORKSPACE_DIRS),
        )

    def delete_project_workspace(
        self,
        project_slug: str,
        *,
        confirm: bool = False,
        archive: bool = False,
    ) -> str | None:
        """Archive or permanently delete a workspace only with explicit confirmation."""
        project_root = self._paths.get_project_root(project_slug)
        if not project_root.exists():
            return None

        if not confirm and not archive:
            raise WorkspaceDeletionNotConfirmedError(
                "Workspace deletion requires confirm=True or archive=True"
            )

        try:
            if archive:
                return self.stage_project_workspace(project_slug)

            shutil.rmtree(project_root)
            return None
        except PermissionError as exc:
            raise StoragePermissionError(
                f"Permission denied removing workspace for {project_slug!r}"
            ) from exc

    def stage_project_workspace(self, project_slug: str) -> str | None:
        """Move a project workspace to _archived for reversible staged deletion/archival."""
        project_root = self._paths.get_project_root(project_slug)
        if not project_root.exists():
            return None
        try:
            archive_root = self._paths.get_archive_dir()
            archive_root.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ%f")
            destination = archive_root / f"{project_slug}-{stamp}"
            shutil.move(str(project_root), str(destination))
            return str(destination)
        except PermissionError as exc:
            raise StoragePermissionError(
                f"Permission denied staging workspace for {project_slug!r}"
            ) from exc

    def restore_staged_workspace(self, project_slug: str, staged_path: str) -> None:
        """Compensating action: restore a staged workspace back to its active location."""
        source = Path(staged_path).resolve()
        archive_root = self._paths.get_archive_dir()
        try:
            source.relative_to(archive_root)
        except ValueError as exc:
            raise StoragePermissionError(
                f"Refusing to restore path outside archive directory: {staged_path!r}"
            ) from exc

        if not source.exists():
            return
        project_root = self._paths.get_project_root(project_slug)
        if project_root.exists():
            return
        try:
            shutil.move(str(source), str(project_root))
        except PermissionError as exc:
            raise StoragePermissionError(
                f"Permission denied restoring workspace for {project_slug!r}"
            ) from exc

    def finalize_staged_deletion(self, staged_path: str) -> None:
        """Permanently delete a previously staged workspace after DB commit."""
        target = Path(staged_path).resolve()
        archive_root = self._paths.get_archive_dir()
        try:
            target.relative_to(archive_root)
        except ValueError as exc:
            raise StoragePermissionError(
                f"Refusing to delete path outside archive directory: {staged_path!r}"
            ) from exc

        if not target.exists():
            return
        try:
            shutil.rmtree(target)
        except PermissionError as exc:
            raise StoragePermissionError(
                f"Permission denied finalizing deletion for {staged_path!r}"
            ) from exc

    def create_directory(self, project_slug: str, relative_path: str) -> str:
        """Create a directory inside the project workspace."""
        target = self._paths.resolve_safe_path(project_slug, relative_path)
        try:
            target.mkdir(parents=True, exist_ok=True)
        except PermissionError as exc:
            raise StoragePermissionError(
                f"Permission denied creating directory {relative_path!r}"
            ) from exc
        return str(target)

    def save_file(
        self,
        project_slug: str,
        relative_path: str,
        content: bytes | str,
        *,
        overwrite: bool = False,
    ) -> FileMetadata:
        """Atomically write a file inside the project workspace."""
        target = self._paths.resolve_safe_path(project_slug, relative_path)
        data = content.encode("utf-8") if isinstance(content, str) else content
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(dir=str(target.parent), prefix=".adb_tmp_")
            tmp_path = Path(tmp_name)
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                if overwrite:
                    os.replace(tmp_path, target)
                else:
                    try:
                        os.link(tmp_path, target)
                    except FileExistsError as exc:
                        raise FileAlreadyExistsError(
                            f"File already exists and overwrite=False: {relative_path!r}"
                        ) from exc
            finally:
                tmp_path.unlink(missing_ok=True)
        except PermissionError as exc:
            raise StoragePermissionError(
                f"Permission denied writing file {relative_path!r}"
            ) from exc

        return self._build_metadata(project_slug, target)

    def read_file(self, project_slug: str, relative_path: str) -> bytes:
        """Read bytes from a file inside the project workspace."""
        target = self._paths.resolve_safe_path(project_slug, relative_path)
        if not target.is_file():
            raise FileNotFoundStorageError(f"File not found: {relative_path!r}")
        try:
            return target.read_bytes()
        except PermissionError as exc:
            raise StoragePermissionError(
                f"Permission denied reading file {relative_path!r}"
            ) from exc

    def delete_file(self, project_slug: str, relative_path: str) -> None:
        """Delete a file inside the project workspace."""
        target = self._paths.resolve_safe_path(project_slug, relative_path)
        if not target.is_file():
            raise FileNotFoundStorageError(f"File not found: {relative_path!r}")
        try:
            target.unlink()
        except PermissionError as exc:
            raise StoragePermissionError(
                f"Permission denied deleting file {relative_path!r}"
            ) from exc

    def list_files(self, project_slug: str, relative_path: str = "") -> list[FileMetadata]:
        """Recursively list files under a workspace directory."""
        target = self._paths.resolve_safe_path(project_slug, relative_path)
        if not target.exists():
            return []
        if target.is_file():
            return [self._build_metadata(project_slug, target)]

        results: list[FileMetadata] = []
        for item in sorted(target.rglob("*")):
            if item.is_file():
                results.append(self._build_metadata(project_slug, item))
        return results

    def file_exists(self, project_slug: str, relative_path: str) -> bool:
        """Return True if the file exists inside the project workspace."""
        target = self._paths.resolve_safe_path(project_slug, relative_path)
        return target.is_file()

    def calculate_checksum(self, project_slug: str, relative_path: str) -> str:
        """Calculate SHA-256 hex checksum for a file inside the project workspace."""
        target = self._paths.resolve_safe_path(project_slug, relative_path)
        if not target.is_file():
            raise FileNotFoundStorageError(f"File not found: {relative_path!r}")
        return _sha256_file(target)

    def get_project_storage_usage(self, project_slug: str) -> StorageUsage:
        """Calculate total bytes, file count, and directory count for a workspace."""
        project_root = self._paths.get_project_root(project_slug)
        if not project_root.exists():
            return StorageUsage(
                project_slug=project_slug,
                workspace_path=str(project_root),
                exists=False,
                total_bytes=0,
                file_count=0,
                directory_count=0,
            )

        total_bytes = 0
        file_count = 0
        directory_count = 0
        for item in project_root.rglob("*"):
            if item.is_file():
                file_count += 1
                total_bytes += item.stat().st_size
            elif item.is_dir():
                directory_count += 1

        return StorageUsage(
            project_slug=project_slug,
            workspace_path=str(project_root),
            exists=True,
            total_bytes=total_bytes,
            file_count=file_count,
            directory_count=directory_count,
        )

    def _build_metadata(self, project_slug: str, file_path: Path) -> FileMetadata:
        """Construct FileMetadata for an existing file within a workspace."""
        project_root = self._paths.get_project_root(project_slug)
        stat = file_path.stat()
        rel = file_path.relative_to(project_root).as_posix()
        return FileMetadata(
            relative_path=rel,
            size_bytes=stat.st_size,
            sha256=_sha256_file(file_path),
            modified_at=datetime.fromtimestamp(stat.st_mtime, tz=timezone.utc),
        )
