"""Abstract storage interface and typed storage result models."""

from abc import ABC, abstractmethod
from datetime import datetime

from pydantic import BaseModel, Field


class FileMetadata(BaseModel):
    """Metadata describing a stored file."""

    relative_path: str = Field(description="Path relative to project workspace root")
    size_bytes: int = Field(ge=0)
    sha256: str = Field(description="SHA-256 hex digest")
    modified_at: datetime = Field(description="Last modified UTC timestamp")


class StorageUsage(BaseModel):
    """Aggregated storage usage statistics for a project workspace."""

    project_slug: str
    workspace_path: str
    exists: bool
    total_bytes: int = Field(ge=0)
    file_count: int = Field(ge=0)
    directory_count: int = Field(ge=0)


class WorkspaceInfo(BaseModel):
    """Result of creating or inspecting a project workspace."""

    project_slug: str
    workspace_path: str
    directories: list[str]


class StorageBackend(ABC):
    """Abstract contract for dataset artifact storage backends."""

    @abstractmethod
    def create_project_workspace(self, project_slug: str) -> WorkspaceInfo:
        """Initialize the standard project directory structure."""

    @abstractmethod
    def delete_project_workspace(
        self,
        project_slug: str,
        *,
        confirm: bool = False,
        archive: bool = False,
    ) -> str | None:
        """Delete or archive a project workspace with explicit confirmation."""

    @abstractmethod
    def create_directory(self, project_slug: str, relative_path: str) -> str:
        """Create a subdirectory inside the project workspace."""

    @abstractmethod
    def save_file(
        self,
        project_slug: str,
        relative_path: str,
        content: bytes | str,
        *,
        overwrite: bool = False,
    ) -> FileMetadata:
        """Persist file contents safely inside the project workspace."""

    @abstractmethod
    def read_file(self, project_slug: str, relative_path: str) -> bytes:
        """Read file bytes from the project workspace."""

    @abstractmethod
    def delete_file(self, project_slug: str, relative_path: str) -> None:
        """Delete a single file from the project workspace."""

    @abstractmethod
    def list_files(self, project_slug: str, relative_path: str = "") -> list[FileMetadata]:
        """List files under a workspace directory."""

    @abstractmethod
    def file_exists(self, project_slug: str, relative_path: str) -> bool:
        """Return True if the target file exists in the project workspace."""

    @abstractmethod
    def calculate_checksum(self, project_slug: str, relative_path: str) -> str:
        """Compute SHA-256 hex checksum for a file in the project workspace."""

    @abstractmethod
    def get_project_storage_usage(self, project_slug: str) -> StorageUsage:
        """Return disk usage metrics for a project workspace."""
