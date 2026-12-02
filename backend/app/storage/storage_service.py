"""Service wrapper and FastAPI dependency for storage operations."""

from app.core.config import get_settings
from app.storage.base import FileMetadata, StorageBackend, StorageUsage, WorkspaceInfo
from app.storage.local_storage import LocalStorage
from app.storage.path_manager import sanitize_slug


class StorageService:
    """High-level storage service delegating to a configured StorageBackend."""

    def __init__(self, backend: StorageBackend) -> None:
        self._backend = backend

    def create_project_workspace(self, project_slug: str) -> WorkspaceInfo:
        """Initialize workspace directories for a project."""
        return self._backend.create_project_workspace(project_slug)

    def delete_project_workspace(
        self,
        project_slug: str,
        *,
        confirm: bool = False,
        archive: bool = False,
    ) -> str | None:
        """Archive or delete a project workspace with explicit confirmation."""
        return self._backend.delete_project_workspace(
            project_slug,
            confirm=confirm,
            archive=archive,
        )

    def stage_project_workspace(self, project_slug: str) -> str | None:
        """Move workspace to staging/archive area prior to DB commit."""
        if isinstance(self._backend, LocalStorage):
            return self._backend.stage_project_workspace(project_slug)
        return self._backend.delete_project_workspace(project_slug, archive=True)

    def restore_staged_workspace(self, project_slug: str, staged_path: str) -> None:
        """Restore a staged workspace if a subsequent DB transaction fails."""
        if isinstance(self._backend, LocalStorage):
            self._backend.restore_staged_workspace(project_slug, staged_path)

    def finalize_staged_deletion(self, staged_path: str) -> None:
        """Permanently remove a staged workspace after DB commit succeeds."""
        if isinstance(self._backend, LocalStorage):
            self._backend.finalize_staged_deletion(staged_path)

    def save_file(
        self,
        project_slug: str,
        relative_path: str,
        content: bytes | str,
        *,
        overwrite: bool = False,
    ) -> FileMetadata:
        """Save a file to the project workspace."""
        return self._backend.save_file(
            project_slug,
            relative_path,
            content,
            overwrite=overwrite,
        )

    def read_file(self, project_slug: str, relative_path: str) -> bytes:
        """Read a file from the project workspace."""
        return self._backend.read_file(project_slug, relative_path)

    def list_files(self, project_slug: str, relative_path: str = "") -> list[FileMetadata]:
        """List files in a project workspace."""
        return self._backend.list_files(project_slug, relative_path)

    def get_project_storage_usage(self, project_slug: str) -> StorageUsage:
        """Return storage usage summary for a project workspace."""
        return self._backend.get_project_storage_usage(project_slug)

    @staticmethod
    def build_slug(name: str) -> str:
        """Generate a sanitized slug from a project name."""
        return sanitize_slug(name)


def get_storage_service() -> StorageService:
    """FastAPI dependency returning a StorageService configured from settings."""
    settings = get_settings()
    backend = LocalStorage(settings.resolved_projects_dir)
    return StorageService(backend)
