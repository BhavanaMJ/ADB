"""Service wrapper and FastAPI dependency for storage operations."""

from app.core.config import Settings, get_settings
from app.core.metrics import record_storage_failure
from app.storage.base import FileMetadata, StorageBackend, StorageUsage, WorkspaceInfo
from app.storage.local_storage import LocalStorage
from app.storage.path_manager import sanitize_slug
from app.storage.s3_storage import S3Storage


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
        if isinstance(self._backend, (LocalStorage, S3Storage)):
            return self._backend.stage_project_workspace(project_slug)
        return self._backend.delete_project_workspace(project_slug, archive=True)

    def restore_staged_workspace(self, project_slug: str, staged_path: str) -> None:
        """Restore a staged workspace if a subsequent DB transaction fails."""
        if isinstance(self._backend, (LocalStorage, S3Storage)):
            self._backend.restore_staged_workspace(project_slug, staged_path)

    def finalize_staged_deletion(self, staged_path: str) -> None:
        """Permanently remove a staged workspace after DB commit succeeds."""
        if isinstance(self._backend, (LocalStorage, S3Storage)):
            self._backend.finalize_staged_deletion(staged_path)

    def _provider_name(self) -> str:
        return "s3" if isinstance(self._backend, S3Storage) else "local"

    def save_file(
        self,
        project_slug: str,
        relative_path: str,
        content: bytes | str,
        *,
        overwrite: bool = False,
    ) -> FileMetadata:
        """Save a file to the project workspace."""
        try:
            return self._backend.save_file(
                project_slug,
                relative_path,
                content,
                overwrite=overwrite,
            )
        except Exception:
            record_storage_failure(provider=self._provider_name(), operation="save_file")
            raise

    def read_file(self, project_slug: str, relative_path: str) -> bytes:
        """Read a file from the project workspace."""
        try:
            return self._backend.read_file(project_slug, relative_path)
        except Exception:
            record_storage_failure(provider=self._provider_name(), operation="read_file")
            raise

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


def build_storage_service(settings: Settings | None = None) -> StorageService:
    """Construct a StorageService configured from explicit or cached settings."""
    cfg = settings or get_settings()
    if cfg.storage_provider == "s3":
        s3_backend = S3Storage(
            bucket=cfg.s3_bucket,
            endpoint_url=cfg.s3_endpoint_url,
            region=cfg.s3_region,
            prefix=cfg.s3_prefix,
            use_ssl=cfg.s3_use_ssl,
            verify_ssl=cfg.s3_verify_ssl,
        )
        return StorageService(s3_backend)
    local_backend = LocalStorage(cfg.resolved_projects_dir)
    return StorageService(local_backend)


def get_storage_service() -> StorageService:
    """FastAPI dependency returning a StorageService configured from settings."""
    return build_storage_service()
